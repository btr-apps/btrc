"""`btrc-build bind`: writes the C declarations that a binding uses into TOML, so that a build needs no header."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import bind_com, bind_eval, bind_gen, bind_structs, conventions, jobs, toolchain
from .build import executable_on_path
from .run import BuildError, describe


def words(part) -> set[str]:
    """Every name in a part of a manifest."""
    if isinstance(part, dict):
        part = [*part, *part.values()]
    return (set(re.findall(r"[A-Za-z_]\w*", part)) if isinstance(part, str)
            else set().union(*map(words, part)) if isinstance(part, list) else set())


def declared(conv, unit, stated: dict[str, tuple], constant: str, entry: dict, every: set[str]) -> dict[str, str]:
    """The C text of each name that a binding names and of all that these use, in the header's order. `stated` has the
    tokens of each name's declaration. A name is empty if no library can have it. `every` has the names that the
    binding uses on any system."""
    chosen, rows = set(), {}
    enums, tags = conv.syntax_set("enum_kw"), conv.syntax_union("struct_kw", "union_kw", "enum_kw")

    def named(statement):  # its words, each with the word before it that says that it's a tag
        return [f"{before} {word}" if before in tags else word for before, word in zip(["", *statement], statement)]

    def is_enum(statement):
        return "{" in statement and not enums.isdisjoint(statement[:statement.index("{")])

    def used(name):  # a parameter can have the name of a function, so only types and the values of enums count
        return name in stated and name not in conv.type_maps and (
            " " in name or name in unit.types or is_enum(stated[name]))

    helpers = [(handle["pattern"], handle[way]) for handle in conv.handles for way in ("retain", "release")
               if handle.get(way) in stated]
    owned = (*entry.get("records", ()), *entry.get("resources", {}).values())
    gives_back = words([each.get(way, "") for each in owned for way in ("retain", "release", "destroy")])
    others = words({key: part for key, part in entry.items() if key not in ("symbols", "on")})
    todo = [stated[name] for name in (*others, *(f"{tag} {name}" for tag in tags for name in others)) if used(name)]
    called = [name for table in entry.get("tables", ()) for name in (table["lookup"], *table["functions"])]
    for call in (call for callback in entry.get("callbacks", ()) for call in callback.get("calls", ())):
        called += [call["symbol"], *(value for value in map(str, call.get("values", {}).values()) if value in unit.consts)]
    overrides = entry.get("overrides", {})
    for name in (*(overrides.get(each, {}).get("of", each) for each in entry.get("symbols", ())), *called,
                 *sorted(gives_back)):
        if leads := next((words([of, rule["functions"]]) for of, method, rule in bind_com.readings(
                bind_com.method_rules(entry), name) if rule and method in stated.get(rule["functions"], ())), None):
            todo += [stated[each] for tag in ("", *tags) for word in leads if used(each := f"{tag} {word}".strip())]
            continue
        real = name in unit.functions and unit.functions[name].symbol or name
        if real in stated:
            todo.append(stated[real])
        elif name not in unit.consts or name in unit.sized:
            rows[name] = ""
        if real != name or real not in stated and name not in rows:  # a macro: another name, or a constant
            rows[name] = constant.format(name=name, value=real if real != name else unit.consts[name].value)
    while todo:
        if (statement := todo.pop()) not in chosen:
            chosen.add(statement)
            todo += [stated[name] for name in named(statement) if used(name)]
            todo += [stated[helper] for pattern, helper in helpers
                     if any(re.search(pattern, f"{name}{star}") for name in statement for star in ("", " *"))]
    groups: dict[tuple, list[str]] = {}
    for name, statement in stated.items():
        if statement in chosen:
            groups.setdefault(statement, []).append(name)
    uses = every.union(*(each for each in chosen if not is_enum(each)), bind_structs.tags_in(
        unit, entry.get("fields", {}), [name for name in unit.types if stated.get(name) in chosen]))
    known, made = set(), {}
    for text, group in groups.items():
        if is_enum(text):
            values = {name: int(unit.consts[name].value) for name in group if name in unit.consts}
            whole = not every.isdisjoint(set(group) - set(values))
            # C11 has no enum with a value above the largest `int`. Without it, the enum has the same type.
            large = {name for name in values if values[name] >= 1 << 31 and all(
                0 <= value < 1 << 32 for value in values.values())}
            text = fewer(text, [each for each in values.items() if each[0] not in large], uses, whole)
            rows |= {name: constant.format(name=name, value=values[name]) for name in values
                     if name in large and (whole or name in uses)}
        known.update(group)
        inside = named(text)[text.index("("):] if "(" in text else ()  # a tag that's new there is gone after the ")"
        ahead = {name: "" for name in inside if " " in name and name not in known and name.split()[0] not in enums}
        known.update(ahead)
        name = min(group, key=lambda each: " " in each)  # `X` before `struct X`
        made[name] = ("" if name in unit.functions and "{" in text  # its code is in the header
                      else "".join(f"{each}; " for each in ahead) + joined(text, group) + ";")
    return made | rows


def fewer(statement: tuple, values: list[tuple[str, int]], every: set[str], whole: bool) -> tuple:
    """An enum with the values that are used, and with those that decide which type C gives it."""
    def kind(some):
        return bind_eval.enum_underlying_kind(some), any(value < 0 for _, value in some)

    kept: list[tuple[str, int]] = []
    for each in values:
        if whole or each[0] in every or not kept or kind(kept) != kind(values) and kind([*kept, each]) != kind(kept):
            kept.append(each)
    begin, end = statement.index("{") + 1, len(statement) - 1 - statement[::-1].index("}")
    body = [token for name, value in kept for token in (name, "=", str(value), ",")]
    return *statement[:begin], *body[:-1], *statement[end:]


def joined(statement: tuple, names: list[str]) -> str:
    """The tokens as a person would write them."""
    text = ""
    for before, word, after in zip(["", *statement], statement, [*statement[1:], ""]):
        if (before, word, after) == ("[", "0", "]"):  # GNU C's array at the end of a structure, which C11 writes as []
            continue
        tight = before in ("", "(", "[", "*") or word in (",", ";", ")", "[", "]") or word == "(" and (
            before == ")" or before in names)
        text += word if tight else f" {word}"
    return text


def from_file(name: str, read: dict[Path, str]) -> str:
    """The hash of the header with this name, among the files that were read."""
    ends = {path: "/" + re.sub(r"\.framework/(Versions/\w+/)?Headers/", "/", path.as_posix()) for path in read}
    paths = sorted((path for path, text in ends.items() if text.endswith(f"/{name}")), key=lambda path: len(path.parts))
    return f" (SHA-256 {read[paths[0]]})" if paths else ""


def version(files: list[str]) -> str:
    """What pkg-config says about a library with one of these files, if it knows the library by that name."""
    names = [re.split(r"\.(?=[a-z])", file)[0].removeprefix(lib) for file in files for lib in ("", "lib")]
    for name in dict.fromkeys(names) if executable_on_path("pkg-config") else ():
        asked = toolchain.start(["pkg-config", "--modversion", name])
        if asked.returncode == 0:
            return f", version {asked.stdout.strip()}"
    return ""


def bind(workspace) -> dict[str, tuple[str, dict[str, str]]]:
    """The files of declarations that a package's bindings name, each with its first comment and its rows."""
    run, root, files = workspace.prog, workspace.package, {}
    manifest, libraries = workspace.query(("manifest", root)), workspace.query(("libraries", root))
    if wrong := manifest["diagnostics"] + libraries["diagnostics"]:
        raise BuildError("E0144", "\n".join(describe(*each) for each in wrong))
    if run.inputs.cc is None:
        raise BuildError("E0147", f"{run.no_compiler()}, and it reads the headers")
    surface = conventions.load_surface(run.language)
    system = bind_gen.active_os(surface, run.target.name)
    loaded = jobs.language({**run.base, "target": system})
    active, wrong = bind_gen.entries_of(manifest["data"], system, surface)
    if wrong:
        raise BuildError("E0144", wrong[0])
    here = [each for each in manifest["data"].get("native", {}).get("bindings", ()) if system in (
        each.get("os") or [system])]
    for entry, whole in zip(here, active):
        if "declarations" not in whole:
            continue
        del whole["declarations"]
        whole["include-dirs"] = [*whole.get("include-dirs", ()), *libraries["includes"].get(entry["module"], ())]
        found, convs, _, wrong, other = bind_gen.resolve_inputs(root, whole, loaded, system)
        if wrong:
            raise BuildError("E0144", wrong[0])
        read, before = {}, {}
        job = bind_gen.job_of(run, root, whole, system, (found, convs, other), not run.target.foreign)
        try:
            conv, unit = bind_gen.read_unit(job, loaded, surface, (read, {}), tokens := {})
        except conventions.BindingError as error:
            raise BuildError(error.code, str(error)) from None
        stated = {name: tuple(each) for name, each in tokens.items()}
        for part in (entry, entry.get("on", {}).get(system, {})):
            if "declarations" not in part:
                continue
            rows = declared(conv, unit, stated, surface.part("module", "cConstant"), whole if before else entry,
                            words([entry.get("symbols", []), entry.get("on", {})]))
            source = " and ".join(name + from_file(name, read) for name in (*part.get("sdk-header", ()),
                                                                            *part.get("header", ())))
            source += version(libraries["files"].get(entry["module"], []))
            files[os.path.join(root, part["declarations"][0])] = (
                f"# `btrc-build bind` wrote this file from {source}. Don't edit it.\n",
                {name: text for name, text in rows.items() if before.get(name) != text})
            before |= rows
    return files


def written(comment: str, rows: dict[str, str]) -> str:
    """The TOML of one file."""
    return comment + "".join(
        f"{name if re.fullmatch(r'[\w-]+', name) else json.dumps(name)} = {json.dumps(text, ensure_ascii=False)}\n"
        for name, text in rows.items())
