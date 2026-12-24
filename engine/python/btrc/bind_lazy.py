"""Lazy transitive `[[native.bindings]]` Salsa query helpers (Pillar 3.1)."""

from __future__ import annotations

from .bind_report import dedup_link_flags


def bind_file(run, owner: str, path: str):
    """Returns digest for a binding module, evaluating dependency entries lazily on first import."""
    [binfo] = yield [("bindings", owner)]
    if path in binfo["digests"]:
        return binfo["digests"][path]
    if path in binfo.get("lazy", ()):
        return (yield [("bind entry", owner, *binfo["lazy"][path])])[0].get("digest") or None
    return None


def bind_inc(run, owner: str, path: str):
    """Returns local include flags and header digests for a binding module."""
    [binfo] = yield [("bindings", owner)]
    if path in binfo.get("local_incs", ()):
        return binfo["local_incs"][path]
    if path in binfo.get("lazy", ()):
        return (yield [("bind entry", owner, *binfo["lazy"][path])])[0].get("local_inc") or [[], [], []]
    return [[], [], []]


def missing_diagnostics(run, path: str):
    """Returns diagnostics when `path` is a lazy binding module whose bind entry failed."""
    if (owner := run.owned_root(path, "bindings")) is not None:
        [binfo] = yield [("bindings", owner)]
        if path in binfo.get("lazy", ()):
            return list((yield [("bind entry", owner, *binfo["lazy"][path])])[0].get("diagnostics", ()))
    return []


def link_flags(run):
    """Deduplicated linker flags across eager and reachable lazy package bindings."""
    answers = yield [*(("bindings", root) for root in run.roots), ("reachable",)]
    bound, reach = answers[:-1], set(answers[-1])
    raw_lists = [binfo["link_flags"] for binfo in bound]
    lazy_q = [("bind entry", r, *args) for r, b in zip(run.roots, bound)
              for p, args in b.get("lazy", {}).items() if p in reach]
    if lazy_q:
        raw_lists.extend(res.get("link_flags", []) for res in (yield lazy_q))
    return dedup_link_flags(raw_lists)
