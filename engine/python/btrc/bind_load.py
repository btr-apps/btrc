"""Modules whose C functions come from a library that the program opens when it runs, classes whose methods are
functions that the library finds for one object, and what is newer than the oldest system that a program runs on."""

import re
from dataclasses import replace

from .bind_shared import check_bind
from .conventions import ClassifiedModule, Convention, RawUnit


def for_system(conv: Convention, target: str, given: list[str]) -> Convention:
    """The convention with the oldest version of the system that a program runs on, which the target's flags or macros
    say."""
    found = [{**row, "least": each.removeprefix(row["least"])} for row in conv.rules_of("system")
             for each in given if target in row["systems"].split(",") and each.startswith(row["least"])]
    return replace(conv, system=found[0]) if found else conv


def newer(conv: Convention, availability: str) -> str:
    """The version of the system that a declaration needs, if a program can run on an older one."""
    numbers = lambda text: [*map(int, re.findall(r"\d+", text))]
    version = max(re.findall(conv.system["since"], availability), key=numbers, default="") if conv.system else ""
    return f"{conv.system['name']} {version}" if version and numbers(version) > numbers(conv.system["least"]) else ""


def refuse(conv: Convention, name: str, availability: str, remedy: str = "") -> None:
    """An error if a program can run on a system that hasn't this one yet."""
    needs = newer(conv, availability)
    check_bind(needs, f"'{name}' needs {needs}, and a program can run on a system from {conv.system.get('least')} "
               f"on{remedy}")


def arrange(mod: ClassifiedModule, unit: RawUnit, load: list[str], entries: list[dict], symbols: list[str]) -> None:
    """Gives each table its functions. The module keeps those that `symbols` has too."""
    variable = next((each.name for each in mod.consts if load and unit.consts[each.symbol].value == each.symbol), "")
    check_bind(bool(variable), f"'{variable}' is a variable, and a program can open only the functions of a library")
    known = {fn.sym_key or fn.name: fn for fn in mod.functions}
    mod.load, mod.link_flags = load, [] if load else mod.link_flags
    mod.tables = [(entry, [replace(known.pop(name) if name not in symbols else known[name], table=entry["name"])
                           for name in entry["functions"]]) for entry in entries]
    mod.functions = [fn for fn in mod.functions if (fn.sym_key or fn.name) in known]
    new = next((fn for fn in mod.functions if fn.newer and fn.kind == "c_fn" and not load), None)
    check_bind(new, f"'{new and new.name}' needs {new and new.newer}, so its library has to be one with `load`")
