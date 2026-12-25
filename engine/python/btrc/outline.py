"""The declarations of one file with their doc comments, without the package that the file is in. The editor's list of
symbols and the pages of the documentation both come from here."""

import json
import os
import re
from pathlib import Path

from . import jobs, loader, reader
from .build import LANGUAGE, ROOT
from .lexer import Tokens, lex, location
from .recovery import extract_doc, fmt_sig


def symbols(language: loader.Language, source: str, parsed: dict, tokens: Tokens) -> list[dict]:
    """The named declarations of a parsed file. A member that a type has without declaring it is none, and a property is
    one, whatever accessors it has. `start` is the line of the first token, which the doc comment is above."""
    found, types, last = {}, {}, len(tokens.starts) - 1
    for each in parsed["declarations"]:
        made, first, label = each["declares"], each["first"], each["label"]
        if not made.get("name"):
            continue
        token = first + (each["tokens"][made["token"]] if each["tokens"] else made["token"])
        if (kind := made.get("kind", "declaration")) == "TypeName":
            types[label] = token
        if (made.get("constructor") or made.get("derived")) and first == types.get(
                loader.split(each["owner"] or "")[0]):
            continue
        line, column = location(source, tokens.starts[min(token, last)])
        start = location(source, tokens.starts[min(first, last)])[0]
        detail = (fmt_sig(language, label, made["parameters"], made.get("result")) if kind == "Function" else
                  source[tokens.starts[first]:tokens.ends[token]] if kind == "Annotation" else
                  kind if kind == "TypeName" else made.get("result") or kind)
        found.setdefault((first, label), {
            "name": label, "kind": kind, "line": line, "column": column, "start": start, "detail": detail,
            "public": made.get("access") == "public", "doc": extract_doc(source, start)})
    return [*found.values()]


def described(path: Path) -> list[dict]:
    """The same for a file that describes a language or a target."""
    source, found = path.read_text(), []
    for each in reader.read(path, path.name):
        line, *others = [int(at.where.rsplit(":", 1)[-1]) for at in (each, *each.annotations) if ":" in at.where] or [1]
        if isinstance(each, reader.Feature):
            form = each.annotation("irreducible") or each.annotation("reducible")
            kind, detail = each.result, form.text() if form else each.name
        else:
            kind, detail = each.keyword, f"{each.keyword} {each.name}"
        start = min([line, *others])
        found.append({"name": each.name, "kind": kind, "line": line, "column": 1, "start": start, "detail": detail,
                      "public": False, "doc": extract_doc(source, start)})
    return found


def outline(language: str, path: str = "", text: str | None = None) -> dict:
    """The symbols of a file, or of a text. `runs` says whether it has a program's entry, and is None if it can't be
    parsed."""
    if text is None and path.endswith(".btrd"):
        return {"diagnostics": [], "runs": False, "symbols": described(Path(path))}
    job = {"source": Path(path).read_text() if text is None else text, "language": language, "identity": "outline"}
    parsed, loaded = json.loads(jobs.parse(job)), jobs.language(job)
    found = parsed.get("declarations")
    runs = None if found is None else any(each["entry"] for each in found)
    return {"diagnostics": parsed["diagnostics"], "runs": runs,
            "symbols": symbols(loaded, job["source"], parsed, lex(job["source"], loaded.symbols)) if found else []}


def entry(language: str) -> dict:
    """The language's name and words, what a program has before and after its statements, by the pattern of `@entry`,
    and the packages that samples in its documentation can use."""
    loaded = jobs.language({"language": language, "identity": "outline"})
    core = {"Library.Core": os.path.join(ROOT, "stdlib", "Core")} if language == os.path.realpath(LANGUAGE) else {}
    found = {"name": loaded.name, "before": "", "after": "", "uses": core,
             "keywords": sorted(loaded.keywords), "types": sorted(loaded.types)}
    feature = next((each for each in loaded.features if each.annotation("entry") is not None), None)
    form = feature and (feature.annotation("irreducible") or feature.annotation("reducible"))
    body = next((each for each in feature.parameters if each.has("body")), None) if form else None
    if body is not None:
        text = form.text()
        for each in feature.parameters:
            if each.takes == "Type" and each.of and not each.has("body"):
                text = re.sub(rf"\b{re.escape(each.name)}\b", loaded.spell(each.of), text)
        if (place := re.search(rf"\b{re.escape(body.name)}\b(?:\s*\.\.\.)?", text)) is not None:
            found |= {"before": text[:place.start()], "after": text[place.end():]}
    return found
