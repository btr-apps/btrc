"""What the check of a declaration gets besides its code: the shape of each type it reaches, and its own declaration."""

from . import layout


def build_shape(type_raw: dict, ctors: list, module: str, package: str, word: str, visible: dict,
                named: bool, own: bool, native: bool, priv_rc: list, full_fn, qual_fn) -> dict:
    """Builds a qualified type shape dictionary for `stages.shape`."""
    generic = {name: f"${name}" for name, _ in type_raw["generics"]}
    consts, fixed = type_raw.get("consts", {}), type_raw.get("fixed", {})
    limits = [each for each in consts.values() if each]
    seen = {each.get("backing") for found in type_raw["functions"].values() for each in found
            if each["access"] != "private"}
    if not own:  # who can't see a private field
        consts = {name: consts[name] for name, _, access, *_ in type_raw["fields"]
                  if name in consts and access != "private"}
        fixed = {name: fixed[name] for name in consts if name in fixed}
    return {"module": module, "package": package, "word": word, "access": type_raw["access"],
            **{name: type_raw[name] for name in ("categories", "reference_counted", "feature", "abstract")},
            **{name: type_raw[name] for name in ("underlying", "variants", "spare", "traced", "immutable", "closing")
               if name in type_raw},
            **layout.shape_extras(type_raw, visible, generic, own, full_fn),
            **({"private_rc": priv_rc} if priv_rc else {}), **({"native": True} if native else {}),
            **({"consts": consts} if consts else {}), **({"fixed": fixed} if fixed else {}),
            **({"limits": limits} if limits else {}),
            **({"asked": asked} if (asked := [name for name in type_raw.get("asked", ()) if name in fixed]) else {}),
            "extends": full_fn(visible, type_raw["extends"], generic),
            "implements": [full_fn(visible, each, generic) for each in type_raw["implements"]],
            "constructors": [{**qual_fn(module, visible, each, named), "package": package} for each in ctors],
            "generics": {generic[name]: category for name, category in type_raw["generics"]},
            "fields": {name: [full_fn(visible, written, generic), access, uninitialized, weak]
                       for name, written, access, uninitialized, weak in type_raw["fields"]
                       if own or access != "private" or name in seen},
            "functions": {name: vis for name, signatures in type_raw["functions"].items()
                          if (vis := [qual_fn(module, visible, each, named) for each in signatures
                                      if own or each["access"] != "private"])}}


def build_own(module: str, package: str, label: str, n: int, types: tuple, declaration: dict) -> dict:
    """Builds the `own` declaration metadata dictionary for `stages.check`."""
    iface = declaration["declares"]
    return {
        "module": module, "package": package, "name": label, "n": n,
        "parameters": iface["parameters"], "generics": iface["generics"], "types": list(types),
        **{k: iface.get(k, []) for k in ("labels", "defaults", "lazy", "closes_params", "exclusive_params",
                                         "constraints", "param_ranges", "proven", "effects", "forbids", "promises",
                                         "consts")},
        **{k: bool(iface.get(k)) for k in ("inline", "constructor", "closes", "mutating", "memberwise", "derived",
                                          "test")},
        "access": iface["access"], "accessor": iface.get("accessor", ""), "result": iface.get("result"),
        "exclusive": iface.get("exclusive", ""),
        "result_range": iface.get("result_range"),
        **({"contracts": declaration["contracts"]} if "contracts" in declaration else {}),
        **({"exported": iface["exported"]} if "exported" in iface else {}),
    }
