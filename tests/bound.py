"""The module that the binder writes, for declarations that a test has read."""

import os
from dataclasses import replace
from functools import cache
from pathlib import Path

import shared_tools  # noqa: F401
from btrc import bind_gen, conventions, jobs


@cache
def language():
    return jobs.language({"language": str(Path(__file__).resolve().parents[1] / "spec"), "identity": "bound"})


def made(conv: conventions.Convention, unit: conventions.RawUnit, symbols: list[str], headers: list[tuple[str, bool]] = (("t.h", False),),
         overrides: dict | None = None, **extras) -> dict:
    """What a binding of these symbols is, as a build has it: `source`, `link_flags` and `classes`."""
    job = {"module": "Mod.Test", "symbols": symbols, "overrides": overrides or {}, "extras": extras, "files": [(*each, "") for each in headers]}
    return bind_gen.module_of(job, conventions.load_surface(language()), replace(conv, store=os.environ["BTRC_TOOL_STORE"]), unit)


def bound(*given, **more) -> str:
    return made(*given, **more)["source"]
