"""Documentation generator and doc-sample compile-and-run test runner.

Extracts `//!` module overviews, `///` symbol doc comments, and fenced code samples from both
`.btrd` language specifications and source files (`.<language>`). Knows no language syntax:
bare snippet samples are wrapped using the loaded language's `@entry` feature pattern.
"""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from . import jobs, loader, reader
from .build import LANGUAGE, build
from .manifest import LOCK, MANIFEST
from .lexer import LexError, lex, location
from .parser import MANY, NODE, ParseError, Parser
from .recovery import extract_doc, fmt_sig

FENCE_OPEN = re.compile(r"^```([^\s`]*)(.*)$")
EXPECT_LINE = re.compile(r"//\s*=>\s*(.*)$")


def file_overview(source: str) -> str:
    """Extracts the leading `//!` overview comment block from a `.btrd` or source file."""
    out: list[str] = []
    for line in source.splitlines():
        stripped = line.strip()
        if stripped.startswith("//!"):
            out.append(stripped[3:].lstrip())
        elif not stripped and not out:
            continue
        else:
            break
    return "\n".join(out)


def extract_samples(doc: str, origin_file: str, base_line: int, lang_name: str) -> list[dict]:
    """Extracts fenced code blocks tagged with `lang_name` from a doc comment string."""
    samples: list[dict] = []
    lines = doc.splitlines()
    i = 0
    while i < len(lines):
        m = FENCE_OPEN.match(lines[i].strip())
        if m and m.group(1) == lang_name:
            mods = m.group(2).strip().split()
            start_line = base_line + i + 1
            body: list[str] = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                body.append(lines[i])
                i += 1
            mode = ("ignore" if "ignore" in mods else "compile-only" if "compile-only" in mods
                    else "error" if "error" in mods else "run")
            expect_code = (mods[mods.index("error") + 1]
                           if mode == "error" and mods.index("error") + 1 < len(mods) else "")
            expected = [em.group(1).strip() for ln in body if (em := EXPECT_LINE.search(ln)) is not None]
            samples.append({
                "file": origin_file, "line": start_line, "mode": mode, "expect_code": expect_code,
                "expected": expected, "code": "\n".join(body) + "\n",
            })
        i += 1
    return samples


def entry_template(loaded: loader.Language) -> tuple[str, str]:
    """Returns `(before_body, after_body)` derived from the language's `@entry` feature pattern."""
    entry_feat = next((f for f in loaded.features if f.annotation("entry") is not None), None)
    if entry_feat is None:
        return "", ""
    ann = entry_feat.annotation("irreducible") or entry_feat.annotation("reducible")
    body_param = next((p for p in entry_feat.parameters if p.has("body")), None)
    if ann is None or body_param is None:
        return "", ""
    pat = ann.text()
    for p in entry_feat.parameters:
        if not p.has("body") and p.takes == "Type" and p.of:
            pat = re.sub(rf"\b{re.escape(p.name)}\b", loaded.spell(p.of), pat)
    marker = re.search(rf"\b{re.escape(body_param.name)}\b(?:\s*\.\.\.)?", pat)
    if marker is None:
        return "", ""
    return pat[:marker.start()], pat[marker.end():]


def has_entry_node(node, patterns) -> bool:
    """Recursively checks whether an AST node contains any feature marked `@entry`."""
    if isinstance(node, list) and node:
        if node[0] == NODE:
            if patterns[node[1]][0].annotation("entry") is not None:
                return True
            return any(has_entry_node(ch, patterns) for ch in node[4])
        if node[0] == MANY:
            return any(has_entry_node(ch, patterns) for ch in node[1])
    return False


def wrap_sample(code: str, loaded: loader.Language) -> str:
    """Wraps bare statements or entry-less declarations using the language's `@entry` pattern."""
    before, after = entry_template(loaded)
    try:
        tokens = lex(code, loaded.symbols)
        decls = Parser(tokens, loaded.grammar).declarations(loaded.top)
        has_entry = any(has_entry_node(raw, loaded.grammar.patterns) for _, raw in decls)
        if has_entry or not before:
            return code
        return f"{code.rstrip()}\n\n{before}\n{after}\n"
    except (LexError, ParseError):
        if not before:
            return code
        indented = "\n".join(f"\t{ln}" if ln.strip() else "" for ln in code.splitlines())
        return f"{before}\n{indented}\n{after}\n"


def btrd_docs(path: Path, loaded: loader.Language) -> dict:
    """Extracts overview, documented declarations, and fenced samples from a `.btrd` file."""
    source = path.read_text()
    overview = file_overview(source)
    items: list[dict] = []
    samples = extract_samples(overview, str(path), 1, loaded.name)
    for decl in reader.read(path, path.name):
        ln = int(decl.where.rsplit(":", 1)[-1]) if ":" in decl.where else 1
        ann_lines = [int(a.where.rsplit(":", 1)[-1]) for a in decl.annotations if ":" in a.where]
        start = min([ln, *ann_lines])
        doc = extract_doc(source, start)
        if isinstance(decl, reader.Feature):
            ann = decl.annotation("irreducible") or decl.annotation("reducible")
            sig = ann.text() if ann is not None else decl.name
            title, kind = decl.name, decl.result
        else:
            title, kind, sig = decl.name, decl.keyword, f"{decl.keyword} {decl.name}"
        if doc:
            samples.extend(extract_samples(doc, str(path), max(1, start - len(doc.splitlines())), loaded.name))
            items.append({"name": title, "kind": kind, "header": sig, "line": ln, "doc": doc})
    return {"title": path.stem, "path": str(path), "overview": overview, "items": items, "samples": samples}


def source_docs(path: Path, loaded: loader.Language, lang_dir: str) -> dict:
    """Extracts overview, public symbol docs, and fenced samples from a source file."""
    source = path.read_text()
    overview = file_overview(source)
    parsed = json.loads(jobs.parse({"source": source, "language": lang_dir, "identity": "docs"}))
    tokens = lex(source, loaded.symbols) if not parsed["diagnostics"] else None
    items: list[dict] = []
    samples = extract_samples(overview, str(path), 1, loaded.name)
    owner_name_tok: dict[str, int] = {}
    seen_decls: set[tuple[int, str]] = set()
    for decl in parsed.get("declarations", []):
        iface = decl["declares"]
        if not iface.get("name"):
            continue
        tok = decl["first"] + (decl["tokens"][iface["token"]] if decl["tokens"] else iface["token"])
        if iface.get("kind") == "TypeName":
            owner_name_tok[decl["label"]] = tok
        # Skip members that a type gets without declaring them, and duplicate property accessors at one token.
        if (iface.get("constructor") or iface.get("derived")) and decl["first"] == owner_name_tok.get(
                loader.split(decl.get("owner") or "")[0]):
            continue
        decl_key = (decl["first"], decl["label"])
        if decl_key in seen_decls:
            continue
        seen_decls.add(decl_key)
        doc_ln = location(source, tokens.starts[min(decl["first"], len(tokens.starts) - 1)])[0] if tokens else 1
        ln = location(source, tokens.starts[min(tok, len(tokens.starts) - 1)])[0] if tokens else 1
        doc = extract_doc(source, doc_ln)
        if doc:
            samples.extend(extract_samples(doc, str(path), max(1, doc_ln - len(doc.splitlines())), loaded.name))
        if iface.get("access") == "public" or doc:
            sig = (fmt_sig(loaded, decl["label"], iface["parameters"], iface.get("result"))
                   if iface.get("kind") == "Function" else iface.get("kind", "")
                   if iface.get("kind") == "TypeName" else source[tokens.starts[decl["first"]]:tokens.ends[tok]]
                   if iface.get("kind") == "Annotation" else iface.get("result") or iface.get("kind", ""))
            items.append({"name": decl["label"], "kind": iface.get("kind", "declaration"),
                          "header": sig, "line": ln, "doc": doc})
    return {"title": path.stem, "path": str(path), "overview": overview, "items": items, "samples": samples}


def collect_docs(paths: list[str | Path], language: str | Path = LANGUAGE) -> list[dict]:
    """Collects documentation records across `.btrd` and language source files or directories."""
    lang_dir = str(Path(language).resolve())
    loaded = jobs.language({"language": lang_dir, "identity": "docs"})
    suffix = f".{loaded.name}"
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            for child in sorted(p.rglob("*")):
                if child.is_file() and child.suffix in (".btrd", suffix) and "build" not in child.relative_to(p).parts:
                    if not str(child.relative_to(p)).startswith("schema"):
                        files.append(child)
        elif p.is_file():
            files.append(p)
    return [btrd_docs(p, loaded) if p.suffix == ".btrd" else source_docs(p, loaded, lang_dir) for p in files]


def render_markdown(doc_entry: dict, lang_name: str) -> str:
    """Renders one module or specification file's extracted docs to Markdown."""
    out = [f"# {doc_entry['title']}", ""]
    if doc_entry["overview"]:
        out += [doc_entry["overview"], ""]
    for item in doc_entry["items"]:
        out += [f"## `{item['name']}`", "", f"```{lang_name}", item["header"], "```", ""]
        if item["doc"]:
            out += [item["doc"], ""]
    return "\n".join(out).rstrip() + "\n"


def write_docs(paths: list[str | Path], out_dir: str | Path, language: str | Path = LANGUAGE) -> list[Path]:
    """Generates Markdown documentation files plus `index.md` into `out_dir`."""
    loaded = jobs.language({"language": str(Path(language).resolve()), "identity": "docs"})
    entries = collect_docs(paths, language)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    index_lines = ["# Documentation", ""]
    counts = {e["title"]: sum(1 for x in entries if x["title"] == e["title"]) for e in entries}
    used_names: set[str] = set()
    for entry in entries:
        stem = entry["title"]
        if counts[stem] > 1:
            parent = Path(entry["path"]).parent.name
            stem = f"{parent}_{stem}" if parent else stem
        cand, n = stem, 2
        while cand in used_names:
            cand, n = f"{stem}_{n}", n + 1
        used_names.add(cand)
        md_name = f"{cand}.md"
        target = dest / md_name
        target.write_text(render_markdown(entry, loaded.name))
        written.append(target)
        index_lines.append(f"- [{cand}]({md_name})")
    index_path = dest / "index.md"
    index_path.write_text("\n".join(index_lines) + "\n")
    written.append(index_path)
    return written


def run_samples(paths: list[str | Path], store: str | Path, language: str | Path = LANGUAGE,
                deps: list[tuple[str, str | Path]] = (), parallel: int = 1) -> list[dict]:
    """Compiles and runs every fenced doc sample found in `paths` against a shared `store`."""
    lang_path = Path(language).resolve()
    loaded = jobs.language({"language": str(lang_path), "identity": "docs"})
    entries = collect_docs(paths, lang_path)
    samples = [s for e in entries for s in e["samples"]]
    results: list[dict] = []
    if not samples:
        return results
    uses = "".join(f"{json.dumps(name)} = {{ path = {json.dumps(os.path.realpath(path))} }}\n" for name, path in deps)
    suffix = f".{loaded.name}"
    with tempfile.TemporaryDirectory(prefix="btrc-docs-") as tmp:
        pkg = Path(tmp) / "DocSample"
        pkg.mkdir()
        (pkg / MANIFEST).write_text(f'[package]\nname = "DocSample"\n\n[dependencies]\n{uses}')
        if (lock := Path(paths[0], LOCK)).is_file():  # the versions of the package that the samples are in
            (pkg / LOCK).write_bytes(lock.read_bytes())
        src_file = pkg / f"Sample{suffix}"
        for sample in samples:
            if sample["mode"] == "ignore":
                results.append({**sample, "ok": True, "message": "ignored", "output": []})
                continue
            wrapped = wrap_sample(sample["code"], loaded)
            src_file.write_text(wrapped)
            res = build(pkg, store, jobs=parallel, language=lang_path)
            if sample["mode"] == "error":
                ok = bool(res.diagnostics) and (
                    not sample["expect_code"] or any(sample["expect_code"] in d for d in res.diagnostics))
                msg = "" if ok else f"expected error {sample['expect_code'] or ''}, got {res.diagnostics!r}"
                results.append({**sample, "ok": ok, "message": msg, "output": []})
                continue
            if res.diagnostics:
                results.append({**sample, "ok": False, "message": "; ".join(res.diagnostics), "output": []})
                continue
            if sample["mode"] == "compile-only" or res.executable is None:
                results.append({**sample, "ok": True, "message": "", "output": []})
                continue
            try:
                proc = subprocess.run([res.executable], capture_output=True, text=True, timeout=30)
            except subprocess.TimeoutExpired as late:
                results.append({**sample, "ok": False, "message": f"no end after {late.timeout} s", "output": []})
                continue
            lines = proc.stdout.splitlines()
            ok = proc.returncode == 0 and (not sample["expected"] or lines == sample["expected"])
            msg = ("" if ok else f"exit={proc.returncode} expected={sample['expected']!r} got={lines!r} {proc.stderr}")
            results.append({**sample, "ok": ok, "message": msg, "output": lines})
    return results
