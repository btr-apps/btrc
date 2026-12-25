"""Where the headers of a system are, and what the readers need to find the end of a bracket in a list of tokens."""

import os
import subprocess
from pathlib import Path

from .bind_eval import C_TOKEN, cast_spec, eval_int, eval_int_typed  # noqa: F401
from .conventions import Convention

BRACKET_PAIR = {"(": ")", "[": "]", "{": "}"}
BRACKET_CLOSE = frozenset(")]}")

def sdk_folders(conv: Convention, role: str) -> list[Path]:
    """The folders of `$SDKROOT` with headers, or with frameworks."""
    root = Path(sdk).resolve() if (sdk := os.environ.get("SDKROOT")) else None
    return [p for each in conv.syntax.get(role, ()) if root and (p := (root / each).resolve()).is_dir()
            and p.is_relative_to(root)]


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


def skip_angle(toks: list[str], pos: int) -> tuple[int, list[str]] | None:
    """Parses a balanced `<...>` ObjC generic/protocol list at `pos`, ignoring `<`/`>` inside brackets."""
    if toks[pos:pos + 1] != ["<"]:
        return None
    depth, inner, pos = 1, [], pos + 1
    while pos < len(toks) and (tok := toks[pos]) not in BRACKET_CLOSE:
        if tok in BRACKET_PAIR:
            if (end := matched_close(toks, pos, tok, BRACKET_PAIR[tok])) < 0:
                return None
            inner += toks[pos:end]
            pos = end
            continue
        pos += 1
        for each in (">", ">") if tok == ">>" else (tok,):  # two lists can end at once
            if not depth:
                return None
            depth += (each == "<") - (each == ">")
            inner += [each] * bool(depth)
        if not depth:
            return (pos, inner) if inner else None
    return None
