"""Modules whose C functions come from a library that the program opens when it runs, classes whose methods are
functions that the library finds for one object, and what is newer than the oldest system that a program runs on."""

import re
from dataclasses import replace

from .bind_shared import check_bind, rt_zero_return
from .bind_rules import format_declared
from .conventions import BoundFunc, ClassifiedModule, Convention, RawUnit, Surface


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


def symbol(unit: RawUnit, name: str) -> str:
    """What the library calls a function. A macro of its header can give it another name."""
    return name in unit.functions and unit.functions[name].symbol or name


def check(surf: Surface, unit: RawUnit, fn: BoundFunc, outs: list, structs: frozenset[str]) -> str:
    """What a wrapper does first. Without the function it throws, or gives zero in realtime code. It opens the library
    if nothing did, but never where nobody can wait, nor with an object of the library, which is open then."""
    part = lambda name: surf.part("library", name)
    waits = not (fn.realtime or fn.thread == "ui" or any(p.role in ("handle", "objc_self") for p in fn.params))
    absent = part("absentAt" if fn.table else "absentUnopened" if waits else "absent").format(
        name=fn.safe_name, symbol=symbol(unit, fn.sym_key or fn.name))
    if not fn.realtime:
        why = part("tooOld").format(system=fn.newer) if fn.newer else part("noFunction" if fn.table else "noLibrary")
        return part("check").format(absent=absent, op=fn.name, why=why)
    return part("checkRealtime").format(absent=absent, ret_zero=rt_zero_return(surf, fn, outs, structs))


def cases(surf: Surface, name: str, tests: dict[str, str]) -> dict[str, str]:
    """An enum with functions, and what says for each of them whether it's there."""
    return {"name": name, "names": ", ".join(tests), "cases": "\n".join(
        surf.part("library", "answer").format(name=name, function=each, test=test) for each, test in tests.items())}


def library(surf: Surface, mod: ClassifiedModule, unit: RawUnit, blocks: list[str]) -> list[str]:
    """`blocks` with the declaration of the library before them, and after them the class that a program asks. A library
    without a function that gives back what another one made isn't the one that this module is for."""
    part, before = lambda name: surf.part("library", name), surf.part("module", "cBridge").partition("{symbol}")[0]
    variable = next((each.name for each in mod.consts if unit.consts[each.symbol].value == each.symbol), "")
    check_bind(bool(variable), f"'{variable}' is a variable, and a program can open only the functions of a library")
    own = {fn.safe_name: symbol(unit, fn.sym_key or fn.name) for fn in mod.functions
           if fn.kind == "c_fn" and not fn.method}
    check_bind(not own, "it has no function that a library could have")
    called = {symbol(unit, name) for name in re.findall(re.escape(before) + r"(\w+)", "\n".join(blocks))}
    files, functions, needs = (", ".join(part("text").format(text=text) for text in texts) for texts in (
        mod.load, dict.fromkeys(own.values()), sorted(called - {*own.values()})))
    tests = {name: part("found").format(symbol=text) for name, text in own.items()}
    return [part("declaration").format(files=files, functions=functions, needs=needs and f"; {needs}"), *blocks,
            surf.main("library").format(**cases(surf, mod.module.rpartition(".")[2], tests))]


def arrange(mod: ClassifiedModule, load: list[str], entries: list[dict], symbols: list[str]) -> None:
    """Gives each table its functions. The module keeps those that `symbols` has too."""
    known = {fn.sym_key or fn.name: fn for fn in mod.functions}
    mod.load, mod.link_flags = load, [] if load else mod.link_flags
    mod.tables = [(entry, [replace(known.pop(name) if name not in symbols else known[name], table=entry["name"])
                           for name in entry["functions"]]) for entry in entries]
    mod.functions = [fn for fn in mod.functions if (fn.sym_key or fn.name) in known]
    new = next((fn for fn in mod.functions if fn.newer and fn.kind == "c_fn" and not load), None)
    check_bind(new, f"'{new and new.name}' needs {new and new.newer}, so its library has to be one with `load`")


def table(surf: Surface, conv: Convention, mod: ClassifiedModule, unit: RawUnit, entry: dict, of: list[BoundFunc],
          made: list[str]) -> str:
    """The class of one table, with the wrappers in `made` as its methods."""
    part, name, look = lambda name: surf.part("library", name), entry["name"], unit.functions.get(entry["lookup"])
    owner = mod.handles.get(entry["owner"])
    check_bind(owner is None, f"table '{name}': no function of the module takes or gives a '{entry['owner']}'")
    check_bind(look is None or len(look.params) != 2, f"table '{name}': '{entry['lookup']}' has to be a function that "
                                                      "takes an object and the name of a function")
    types = [format_declared(each.type, conv.first_token("const_tok")) for each in look.params]
    own = {fn.safe_name: symbol(unit, fn.sym_key or fn.name) for fn in of}
    absent = part("absent").format(symbol=symbol(unit, look.name))
    inside = lambda text: re.sub("(?m)^(?=.)", "\t", text)
    lines = lambda key: "\n".join(part(key).format(name=each, table=name, symbol=text) for each, text in own.items())
    return part("table").format(
        **cases(surf, name, {each: part("foundAt").format(name=each) for each in own}), owner=owner.name,
        raw_type=owner.raw_type, lookup=look.name, owner_type=types[0], name_type=types[1], fields=lines("place"),
        finds=lines("find"), check=mod.load and inside(part("check").format(
            absent=absent, op=look.name, why=part("noLibrary"))) + "\n" or "",
        methods="\n\n".join(map(inside, made)))
