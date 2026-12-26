"""`btrc-build bind`: writes the C declarations that a binding uses into TOML, so that a build needs no header."""

import json
from dataclasses import replace
from pathlib import Path

from . import bind_com, bind_gen, bind_headers, bind_structs, conventions, jobs, tools
from .run import BuildError, describe


def bind(workspace) -> list[str]:
    """Writes the files of declarations that a package's bindings name, and returns a line about each. The headers are
    read here, as a build reads them. What a file needs of them is up to tools/declarations."""
    run, root, asked, said = workspace.prog, workspace.package, [], []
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
        if "declarations" not in whole or not whole.keys() & {"header", "sdk-header", "idl"}:  # written by hand
            continue
        del whole["declarations"]
        whole["include-dirs"] = [*whole.get("include-dirs", ()), *libraries["includes"].get(entry["module"], ())]
        found, convs, _, wrong, other = bind_gen.resolve_inputs(root, whole, loaded, system)
        if wrong:
            raise BuildError("E0144", wrong[0])
        if (foreign := run.target.foreign) and other and any(is_sdk for _, is_sdk, _ in found):
            raise BuildError("E0147", bind_gen.not_for(run, system, run.advice))
        read = {}
        try:
            conv = conventions.load_conventions(loaded).get(whole.get("conventions"))
            if conv and conv.reader != "c":  # the tool writes a package: the declarations, and classes over them
                wanted = replace(conv, store=run.store.root), whole.get("symbols", ())
                lines = "" if "idl" in whole else bind_headers.includes(conv, found)
                [files] = bind_gen.ask_compiler(*wanted, whole["module"], run.inputs.cc, lines) if lines else (
                    bind_gen.ask_reader(*wanted, [path for *_, path in found], whole["module"]))
                (folder := Path(root, entry["declarations"][0]).parent).mkdir(exist_ok=True)
                for name, text in bind_headers.Rows(files).items():
                    (folder / name).write_text(text, "utf-8")
                    said.append(f"{folder / name}: {len(text.splitlines())} lines")
                continue
            job = bind_gen.job_of(run, root, whole, system, (found, convs, other), not foreign)
            conv, unit = bind_gen.read_unit(job, loaded, surface, (read, {}), tokens := {})
        except conventions.BindingError as error:
            raise BuildError(error.code, f"{entry['module']}: {error}") from None
        asked.append({
            "entry": entry, "whole": whole, "system": system, "root": root, "stated": tokens,
            "hashes": {path.as_posix(): found for path, found in read.items()},
            "libraries": libraries["files"].get(entry["module"], []),
            "tags": [*conv.syntax_union("struct_kw", "union_kw", "enum_kw")], "enums": [*conv.syntax_union("enum_kw")],
            "handles": conv.handles, "types": [*unit.types], "sized": [*unit.sized],
            "functions": {name: each.symbol for name, each in unit.functions.items()},
            "constants": {name: each.value for name, each in unit.consts.items()},
            "methods": [[[rule["of"], rule["functions"]] for rule in bind_com.method_rules(each)]
                        for each in (entry, whole)],
            "own": {name: each[0] for name, each in bind_structs.tags_of(unit, entry.get("fields", {})).items()},
            "constant": surface.part("module", "cConstant")})
    if asked:
        said += [line.decode() for line in tools.ask(run.store.root, "declarations", json.dumps(asked).encode())]
    return said
