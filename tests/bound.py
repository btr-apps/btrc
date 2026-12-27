"""The module that the binder writes, for declarations that a test has read."""

import json
import os
from dataclasses import replace
from functools import cache
from pathlib import Path

import shared_tools  # noqa: F401
from btrc import bind_gen, bind_headers, conventions, jobs
from declared import RawUnit, written


@cache
def language():
    return jobs.language({"language": str(Path(__file__).resolve().parents[1] / "spec"), "identity": "bound"})


def made(conv: conventions.Convention, unit: RawUnit, symbols: list[str], headers: list[tuple[str, bool]] = (("t.h", False),),
         overrides: dict | None = None, **extras) -> dict:
    """What a binding of these symbols is, as a build has it: `source`, `link_flags` and `classes`."""
    surface, conv = conventions.load_surface(language()), replace(conv, store=os.environ["BTRC_TOOL_STORE"])
    binding = {"module": "Mod.Test", "symbols": symbols, "overrides": overrides or {}, "entry": extras, "load": [], "headers": headers,
               "language": surface.said, "declared": []}
    for name, is_sdk in headers:
        bind_headers.check_lit(name, "header", "<>" if is_sdk else "")
    parts = unit.parts or written([unit.functions, unit.types, unit.tags, unit.consts])
    head, *text = bind_headers.ask(conv, "binder", bind_headers.request(
        conv, surface, header="", divided=False, stands=True, wanted=symbols, binding=binding), *parts)
    said = json.loads(head)
    if "refused" in said:
        raise conventions.BindingError(said["refused"])
    return {**said, "source": text[0].decode()}


def bound(*given, **more) -> str:
    return made(*given, **more)["source"]
