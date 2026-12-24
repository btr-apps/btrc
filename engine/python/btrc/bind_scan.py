"""Foreign-header locator and token utilities.

Handles comment/continuation stripping, balanced bracket skipping and top-level delimiter splitting. All SDK
search-path rules come declaratively from `Convention`.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from .bind_eval import C_TOKEN, cast_spec, eval_int, eval_int_typed  # noqa: F401
from .conventions import Convention

BRACKET_PAIR = {"(": ")", "[": "]", "{": "}"}
BRACKET_CLOSE = frozenset(")]}")

def sdk_folders(conv: Convention, role: str) -> list[Path]:
    """The folders of `$SDKROOT` with headers, or with frameworks."""
    sdk = os.environ.get("SDKROOT")
    return [Path(sdk, each) for each in conv.syntax.get(role, ()) if Path(sdk, each).is_dir()] if sdk else []


def sdk_flags(conv: Convention, cc: str, is_sdk: bool = True) -> list[str]:
    """What tells a compiler for another system where the headers in `$SDKROOT` are, and the ones that come with any
    compiler, such as stddef.h."""
    basic = subprocess.run([cc, "-print-file-name=include"], capture_output=True, text=True).stdout.strip()
    folders = [(flag, str(each)) for flag, role in (("-isystem", "sdk_folders"), ("-iframework", "sdk_frameworks"))
               for each in sdk_folders(conv, role)] if is_sdk else []
    return [part for pair in [*folders, ("-isystem", basic)] for part in pair]


def system_of_headers(conv: Convention, target: str, host: str) -> str:
    """The system whose headers are there: the one that `$SDKROOT` has a header of, `target` if it has none that only
    another system's SDK has, and `host` without `$SDKROOT`."""
    found = [rule["systems"].split(",") for rule in conv.rules_of("sdk_of")
             if any((folder / rule["header"]).is_file() for folder in sdk_folders(conv, "sdk_folders"))]
    if not os.environ.get("SDKROOT"):
        return host
    return target if not found or any(target in each for each in found) else found[0][0]


def skip_balanced(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Advances past a balanced bracket group starting at `pos`."""
    if pos < len(toks) and toks[pos] != open_ch:
        return pos + 1
    return len(toks) if (end := matched_close(toks, pos, open_ch, close_ch)) < 0 else end


def matched_close(toks: list[str], pos: int, open_ch: str, close_ch: str) -> int:
    """Returns index after a matched, properly nested `open_ch..close_ch` group at `pos`, or `-1`."""
    if pos >= len(toks) or toks[pos] != open_ch:
        return -1
    stack, pos = [close_ch], pos + 1
    while pos < len(toks):
        t = toks[pos]
        if t in BRACKET_PAIR:
            stack.append(BRACKET_PAIR[t])
        elif t in BRACKET_CLOSE:
            if not stack or stack[-1] != t:
                return -1
            stack.pop()
            if not stack:
                return pos + 1
        pos += 1
    return -1


def split_delim(toks: list[str], delim: str, opens: str = "([{", closes: str = ")]}",
                allow_angle: bool = False) -> list[list[str]]:
    """Splits `toks` on top-level occurrences of `delim`, optionally balancing ObjC `<...>`."""
    chunks, cur, depth, adep = [], [], 0, 0
    for t in [*toks, delim]:
        if t in opens:
            depth += 1
        elif t in closes and depth > 0:
            depth -= 1
        elif allow_angle and depth == 0 and t == "<":
            adep += 1
        elif allow_angle and depth == 0 and t == ">" and adep > 0:
            adep -= 1
        elif allow_angle and depth == 0 and t == ">>" and adep > 0:
            adep = max(0, adep - 2)
        if t == delim and depth == 0 and adep == 0:
            if cur:
                chunks.append(cur)
            cur = []
        else:
            cur.append(t)
    if cur:
        chunks.append(cur[:-1] if cur[-1] == delim else cur)
    return chunks


def skip_angle(toks: list[str], pos: int) -> tuple[int, list[str]] | None:
    """Parses a balanced `<...>` ObjC generic/protocol list at `pos`, ignoring `<`/`>` inside brackets."""
    if pos >= len(toks) or toks[pos] != "<":
        return None
    adep, bdep, inner = 1, 0, []
    for i in range(pos + 1, len(toks)):
        t = toks[i]
        if t in BRACKET_PAIR:
            bdep += 1
        elif t in BRACKET_CLOSE:
            if bdep == 0:
                return None
            bdep -= 1
        elif bdep == 0:
            if t == "<":
                adep += 1
            elif t == ">":
                adep -= 1
                if adep == 0:
                    return (i + 1, inner) if inner else None
            elif t == ">>":
                if adep < 2:
                    return None
                if adep == 2:
                    return i + 1, [*inner, ">"]
                adep -= 2
                inner.extend((">", ">"))
                continue
        inner.append(t)
    return None
