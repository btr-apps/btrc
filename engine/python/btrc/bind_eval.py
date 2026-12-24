"""C11 constant-expression evaluator for foreign SDK headers (ISO C11 §6.3.1.8 & §6.4.4.1).

Tracks 32/64-bit integer width and target-dependent `long` width across unary/binary operators,
validated casts, character/FourCC literals, and macro/enum symbol tables without clang.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .conventions import Convention, RawConst

C_TOKEN = re.compile(  # C11 6.4, where a number is any run that starts like one, as the `10_15` of `__MAC_##version`
    r'@[A-Za-z_]\w*|[A-Za-z_]\w*|\.?[0-9](?:[eEpP][+-]|[\w.])*|'
    r'"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|\'(?:\\[^\n]|[^\'\\\n])*(?:\'|\\?(?:\n|$))|'
    r'\.\.\.|\#\#|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
INT_LIT = re.compile(r'\A(?:0[xX][0-9A-Fa-f]+|0[bB][01]+|[0-9]+)[uUlL]*\Z')
DEC_INT = re.compile(r'\A-?(?:0|[1-9][0-9]*)\Z')
MAX_TOKENS, MAX_NESTING = 4096, 63  # of one constant expression; C11 5.2.4.1 asks for 63 levels of parentheses
COMPARE = {"==": lambda l, r: l == r, "!=": lambda l, r: l != r, "<": lambda l, r: l < r, ">": lambda l, r: l > r,
           "<=": lambda l, r: l <= r, ">=": lambda l, r: l >= r}
LOGIC = {"||": lambda l, r: bool(l or r), "&&": lambda l, r: bool(l and r), **COMPARE}
DIVIDE = {"/": lambda l, r: abs(l) // abs(r) * (1 if (l < 0) == (r < 0) else -1),  # C drops the fraction
          "%": lambda l, r: abs(l) % abs(r) * (-1 if l < 0 else 1)}
OPERATORS = {**LOGIC, **DIVIDE, "|": lambda l, r: l | r, "^": lambda l, r: l ^ r, "&": lambda l, r: l & r,
             "<<": lambda l, r: l << r, ">>": lambda l, r: l >> r, "+": lambda l, r: l + r, "-": lambda l, r: l - r,
             "*": lambda l, r: l * r}
RANKS = {op: rank for rank, ops in enumerate((
    ("||",), ("&&",), ("|",), ("^",), ("&",), ("==", "!="), ("<", ">", "<=", ">="), ("<<", ">>"), ("+", "-"),
    ("*", "/", "%"))) for op in ops}
UNDEFINED = "undefined"  # what a division by zero or an overflow gives: C refuses it only where it is evaluated
NO_VALUE = (None, UNDEFINED)
CHAR_ESC = {"n": 10, "r": 13, "t": 9, "\\": 92, "'": 39, '"': 34, "a": 7, "b": 8, "f": 12, "v": 11}


def _skip_parens(toks: list[str], pos: int) -> int:
    depth = 0
    while pos < len(toks):
        depth, pos = depth + (1 if toks[pos] == "(" else (-1 if toks[pos] == ")" else 0)), pos + 1
        if depth == 0:
            return pos
    return pos


def cast_spec(conv: Convention, type_ranges: dict[str, tuple[int, int]] | None = None
              ) -> tuple[frozenset[str], dict[str, tuple[int, int]], frozenset[str]]:
    """Builds known C scalar cast token words, target `(lo, hi)` ranges, and droppable qualifiers."""
    words = {w for k in conv.type_maps for w in k.split()} | set(conv.syntax_set("qualifiers"))
    drop = conv.syntax_union("const_tok", "const_kw", "ptr_drop_qual")
    ranges: dict[str, tuple[int, int]] = {}
    if type_ranges:
        for k, entry in conv.type_maps.items():
            if (rng := type_ranges.get(entry.get("to", ""))) is not None:
                ranges[k] = (0, rng[1] - rng[0]) if entry.get("check") == "nonNegative" and rng[0] < 0 else rng
        if (ul_k := conv.first_token("ulong_type")) and ul_k in ranges:
            ranges["__ul__"] = ranges[ul_k]
    return frozenset(words), ranges, drop


def resolve_scalar_type(name: str, unit_types: dict, parse_ref) -> str:
    """Resolves a C scalar type name through `unit_types` aliases, returning `""` on non-scalar targets."""
    tr = parse_ref(name.split(), {}, False)
    if tr.c_tag or tr.pointers > 0:
        return ""
    cur, seen = tr.raw, set()
    while cur and cur not in seen:
        td = unit_types.get(cur)
        if td is None:
            break
        if (td.kind != "type_alias" or td.target is None or td.target.pointers > 0
                or td.target.c_tag or td.target.array_len is not None or td.target.fn_ptr is not None):
            return ""
        seen.add(cur)
        cur = td.target.raw
    return cur


def match_str_macro(btoks: list[str], skip_bal, const_macros: dict[str, str]) -> tuple[str, str] | None:
    """Matches a C string-literal or `const_macro("...")` `#define` body into `(value, type_hint)`."""
    is_str = lambda ts: bool(ts) and all(
        len(t) >= 2 and t[0] == '"' and t[-1] == '"' and (len(t) - 1 - len(t[:-1].rstrip("\\"))) % 2 == 0 for t in ts)
    if is_str(btoks):
        return " ".join(btoks), "<cstr>"
    if (len(btoks) >= 4 and btoks[0] in const_macros and btoks[1] == "(" and btoks[-1] == ")"
            and skip_bal(btoks, 1, "(", ")") == len(btoks) and is_str(btoks[2:-1])):
        return " ".join(btoks[2:-1]), const_macros[btoks[0]]
    return None


def eval_enum_body(toks: list[str], header: str, real, type_hint: str, cast_ranges: dict, enum_vals: dict,
                   consts: dict, resolve_fn, eval_fn, skip_bal, split_fn) -> tuple[list, bool, list[str]]:
    """Evaluates C/ObjC enum enumerators with fixed-underlying or plain ISO C11 §6.7.2.2 typing."""
    if not toks or toks[0] != "{":
        return [], False, []
    if (end := skip_bal(toks, 0, "{", "}") - 1) <= 0 or toks[end] != "}":
        return [], True, []
    chunks = [cur for cur in split_fn(toks[1:end], ",", "(", ")") if cur[0].isidentifier()]
    fixed, names = type_hint != "<int_lit>", [cur[0] for cur in chunks]
    under_rng = cast_ranges.get(resolve_fn(type_hint)) if fixed else None
    drop = lambda nm: (enum_vals.pop(nm, None), consts.pop(nm, None))
    if fixed and cast_ranges and under_rng is None:
        for nm in names:
            drop(nm)
        return [], True, names
    items, failed = [], False
    next_pair: tuple[int, int] | None = convert_enum_val(0, under_rng, True) if under_rng else (0, 0)
    for cur in chunks:
        vname = cur[0]
        if "=" in cur:
            tv = eval_fn(cur[cur.index("=") + 1:])
            cur_pair = (None if tv is None else convert_enum_val(tv[0], under_rng, True) if under_rng
                        else ((tv[0], 0) if -0x80000000 <= tv[0] <= 0x7FFFFFFF else tv))
        else:
            cur_pair = (convert_enum_val(next_pair[0], under_rng, False)
                        if under_rng else next_pair) if next_pair else None
        if cur_pair is None:
            drop(vname)
            failed, next_pair = True, None
            continue
        enum_vals[vname] = cur_pair
        consts[vname] = RawConst(vname, str(cur_pair[0]), type_hint, header, False, True, header_path=real)
        items.append((vname, cur_pair[0]))
        next_pair = next_enum_val(cur_pair[0], cur_pair[1])
    if under_rng is None and items:
        if failed or (ek := enum_underlying_kind(items)) is None:
            failed = True
            for vn, _ in items:
                drop(vn)
        else:
            enum_vals.update((vn, (vv, ek)) for vn, vv in items)
    return items, failed, names


def convert_c_const(val: int, rng: tuple[int, int] | None, is_bool: bool = False) -> tuple[int, int] | None:
    """Converts an evaluated constant value to a C scalar type, as a cast does: GCC, clang and MSVC all wrap a value
    that a signed type can't hold."""
    if is_bool:
        return (val, 0) if val in (0, 1) else None
    if rng is None:
        return None
    lo, hi = rng
    if lo == 0 and hi > 0:
        return val if val in NO_VALUE else val & hi, (3 if hi == 0xFFFFFFFFFFFFFFFF else (1 if hi == 0xFFFFFFFF else 0))
    return val if val in NO_VALUE else (val - lo & hi - lo) + lo, 2 if hi > 0x7FFFFFFF else 0


def next_enum_val(val: int, k: int) -> tuple[int, int] | None:
    """Advances an enum value by 1, promoting its arithmetic kind across 32/64-bit boundaries."""
    nv = val + 1
    if nv > 0xFFFFFFFFFFFFFFFF:
        return None
    if (k == 0 and nv > 0x7FFFFFFF) or (k == 1 and nv > 0xFFFFFFFF) or (k == 2 and nv > 0x7FFFFFFFFFFFFFFF):
        return nv, (2 if k == 0 else 3)
    return nv, k


def convert_enum_val(val: int, rng: tuple[int, int], is_explicit: bool) -> tuple[int, int] | None:
    """Checks fixed-underlying enum representability (no auto-increment wrap; rejects out-of-range)."""
    lo, hi = rng
    if not is_explicit:
        return convert_c_const(val, rng) if lo <= val <= hi else None
    if lo == 0 and hi > 0:
        return convert_c_const(val, rng) if -(hi + 1) // 2 <= val <= hi else None
    return convert_c_const(val, rng) if lo <= val <= hi else None


def enum_underlying_kind(items: list[tuple[str, int]]) -> int | None:
    """Chooses Clang/C11 underlying arithmetic kind for a plain C enum from its enumerator values."""
    lo, hi = min(v for _, v in items), max(v for _, v in items)
    if -0x80000000 <= lo and hi <= 0x7FFFFFFF:
        return 0
    if lo >= 0:
        return 1 if hi <= 0xFFFFFFFF else 3
    return 2 if -0x8000000000000000 <= lo and hi <= 0x7FFFFFFFFFFFFFFF else None


def parse_char_lit(tok: str, unsigned: bool | None = None) -> int | None:
    """The value of a character constant. One of 128 or more needs to know if the target's `char` is unsigned."""
    if len(tok) < 3 or tok[0] != "'" or tok[-1] != "'":
        return None
    s, i, vals = tok[1:-1], 0, []
    while i < len(s):
        if s[i] == "\\":
            if i + 1 >= len(s):
                return None
            ch = s[i + 1]
            if ch in CHAR_ESC:
                vals.append(CHAR_ESC[ch])
                i += 2
            elif "0" <= ch <= "7":
                end = i + 1
                while end < len(s) and end - (i + 1) < 3 and "0" <= s[end] <= "7":
                    end += 1
                if (ov := int(s[i + 1:end], 8)) > 255:
                    return None
                vals.append(ov)
                i = end
            elif ch == "x":
                end = i + 2
                while end < len(s) and s[end] in "0123456789abcdefABCDEF":
                    end += 1
                if end == i + 2 or (hv := int(s[i + 2:end], 16)) > 255:
                    return None
                vals.append(hv)
                i = end
            else:
                return None
        else:
            if (o := ord(s[i])) > 127:
                return None
            vals.append(o)
            i += 1
    if len(vals) == 1 and vals[0] >= 128:
        return None if unsigned is None else vals[0] - (0 if unsigned else 256)
    if not 1 <= len(vals) <= 4:
        return None
    val = int.from_bytes(vals, "big")
    return val - 0x100000000 if val >= 0x80000000 else val


@lru_cache(1024)
def _parse_int_lit(tok: str, ul_w: int = -1, char_unsigned: bool | None = None) -> tuple[int, int] | None:
    if tok.startswith("'"):
        return None if (cv := parse_char_lit(tok, char_unsigned)) is None else (cv, 0)
    if not INT_LIT.match(tok):
        return None
    digits = tok.rstrip("uUlL")
    suf = tok[len(digits):].lower()
    is_oct = len(digits) > 1 and digits[0] == "0" and "0" <= digits[1] <= "9"
    is_nondec = is_oct or digits.startswith(("0x", "0X", "0b", "0B"))
    try:
        v = int(digits, 8) if is_oct else int(digits, 0)
    except ValueError:
        return None
    if v > 0xFFFFFFFFFFFFFFFF:
        return None
    if "u" in suf:
        if "ll" in suf or v > 0xFFFFFFFF:
            return v, 3
        return (v, 3 if ul_w == 64 else (1 if ul_w == 32 else -2)) if "l" in suf else (v, 1)
    if not is_nondec and v > 0x7FFFFFFFFFFFFFFF:
        return None
    if "ll" in suf:
        return v, (3 if is_nondec and v > 0x7FFFFFFFFFFFFFFF else 2)
    if "l" in suf:
        if v > 0xFFFFFFFF:
            return v, (3 if is_nondec and v > 0x7FFFFFFFFFFFFFFF else 2)
        if v > 0x7FFFFFFF:
            return v, (2 if ul_w == 64 or not is_nondec else (1 if ul_w == 32 else -2))
        return v, (2 if ul_w == 64 else (0 if ul_w == 32 else -1))
    if v <= 0x7FFFFFFF:
        return v, 0
    if v <= 0xFFFFFFFF:
        return v, (1 if is_nondec else 2)
    return v, (3 if is_nondec and v > 0x7FFFFFFFFFFFFFFF else 2)


def _uac(lk: int, rk: int) -> int:
    if lk >= 0 and rk >= 0:
        return max(lk, rk)
    return 3 if 3 in (lk, rk) else ((-2 if -2 in (lk, rk) else 2) if 2 in (lk, rk)
                                    else (-2 if (-2 in (lk, rk) or 1 in (lk, rk)) else -1))


def _wrap_int(val: int | str | None, k: int, strict: bool = False) -> tuple[int | str | None, int]:
    if val in NO_VALUE:
        return val, k
    half = 1 << (63 if k in (2, 3) else 31)
    if k in (1, 3):
        return val & 2 * half - 1, k
    fits = not strict and 0 <= val < 2 * half if k == -2 else -half <= val < half
    return val if fits else UNDEFINED, k


def _apply(op: str, left, v: tuple[int | None, int]) -> tuple[int | None, int] | None:
    """The value of an operator with `v` after it. `left` is its first operand, or the range of a cast."""
    if op == "cast":
        return None if left is None else convert_c_const(v[0], left)
    if op == ":":
        test, yes = left
        return _wrap_int(test[0] if test[0] in NO_VALUE else (yes if test[0] else v)[0], _uac(yes[1], v[1]))
    if left is None:
        if v[0] in NO_VALUE or op == "!":
            return v[0] if v[0] in NO_VALUE else int(v[0] == 0), 0 if op == "!" else v[1]
        return v if op == "+" else _wrap_int(-v[0] if op == "-" else ~v[0], v[1], True)
    if op in ("&&", "||") and left[0] not in NO_VALUE and bool(left[0]) == (op == "||"):
        return int(op == "||"), 0
    k = left[1] if op in ("<<", ">>") else _uac(left[1], v[1])
    values, kind = (left[0], v[0]), 0 if op in LOGIC else k
    if (op in COMPARE or op in DIVIDE) and None not in values:  # these depend on the type that both operands take
        values = _wrap_int(left[0], k)[0], _wrap_int(v[0], k)[0]
    if UNDEFINED in values or None in values:
        return UNDEFINED if UNDEFINED in values else None, kind
    if op in ("<<", ">>") and (not 0 <= v[0] < (64 if k in (2, 3) else 32)
                               or (op == "<<" and k in (0, 2, -1) and left[0] < 0)) or op in DIVIDE and not values[1]:
        return UNDEFINED, k
    return _wrap_int(int(OPERATORS[op](*values)), kind)


def eval_int_typed(expr: str | list[str], known: dict[str, int | tuple[int, int]],
                   cast_types: frozenset[str] = frozenset(),
                   cast_ranges: dict[str, tuple[int, int]] | None = None,
                   drop_quals: frozenset[str] = frozenset(),
                   int_macros: frozenset[str] = frozenset(),
                   size_ops: frozenset[str] = frozenset(),
                   char_unsigned: bool | None = None,
                   max_nesting: int = MAX_NESTING) -> tuple[int | None, int] | None:
    """Evaluates C integer constant expressions with C11 §6.3.1.8 conversions and returns `(val, kind)`.

    Only the C compiler knows the size of a record or a pointer. What depends on one has a kind, and None for `val`.
    """
    toks = C_TOKEN.findall(expr) if isinstance(expr, str) else expr
    if not toks or len(toks) > MAX_TOKENS:
        return None
    ul_rng = cast_ranges.get("__ul__") if cast_ranges else None
    ul_w = (-1 if not ul_rng else (64 if ul_rng[1] == 0xFFFFFFFFFFFFFFFF else (32 if ul_rng[1] == 0xFFFFFFFF else -1)))
    def scalar(words: list[str]) -> tuple[int, int] | None:
        return (cast_ranges or {}).get(" ".join(w for w in words if w not in drop_quals))

    pos, level = 0, 0
    held = []  # what waits for the operand after it: how tightly it binds, the operator, and its first operand
    while pos < len(toks):
        tok, pos = toks[pos], pos + 1
        after = toks[pos] if pos < len(toks) else ""
        if tok in int_macros and after == "(":
            continue
        if tok == "-" and "u" not in after.lower() and after.rstrip("lL") == "9223372036854775808":
            v, pos = (-0x8000000000000000, 2), pos + 1
        elif tok in ("-", "+", "~", "!"):
            held.append((len(RANKS), tok, None))
            continue
        elif tok == "(":
            end = _skip_parens(toks, pos - 1) if after in cast_types else len(toks)
            if end < len(toks) and all(w in cast_types and w not in known for w in toks[pos:end - 1]):
                held.append((len(RANKS), "cast", scalar(toks[pos:end - 1])))
                pos = end
            else:
                held.append((-2, tok, None))
                level += 1
                if level > max_nesting:
                    return None
            continue
        elif tok in size_ops and after == "(":
            start, pos = pos + 1, _skip_parens(toks, pos)
            rng = scalar(toks[start:pos - 1])
            v = None if rng is None else (rng[1] - rng[0]).bit_length() // 8, 3
        elif (v := _parse_int_lit(tok, ul_w, char_unsigned)) is None and tok in known:
            v = known[tok]
            v = v if isinstance(v, tuple) else (v, 2 if (v < -0x80000000 or v > 0x7FFFFFFF) else 0)
        while True:  # `v` is an operand, and what binds it more tightly than the next operator takes it
            op = toks[pos] if pos < len(toks) else ""
            rank = RANKS.get(op, 0 if op == "?" else -1)
            while v is not None and held and held[-1][0] >= rank:
                v = _apply(*held.pop()[1:], v)
            if v is None or not op:
                return None if held or v is None or v[0] == UNDEFINED else v
            pos += 1
            if op != ")" or not held or held.pop()[1] != "(":
                break
            level -= 1
        if op in RANKS or op == "?":
            held.append((rank if op in RANKS else -2, op, v))
        elif op == ":" and held and held[-1][1] == "?":
            held.append((-1, op, (held.pop()[2], v)))
        else:
            return None
    return None


def eval_int(expr: str, known: dict[str, int | tuple[int, int]],
             cast_types: frozenset[str] = frozenset(),
             cast_ranges: dict[str, tuple[int, int]] | None = None,
             drop_quals: frozenset[str] = frozenset()) -> int | None:
    """Evaluates C integer constant expressions and returns the integer value or None."""
    res = eval_int_typed(expr, known, cast_types, cast_ranges, drop_quals)
    return None if res is None else res[0]


def parse_const_int(val_str: str) -> int | None:
    """Parses a pre-evaluated decimal integer string or evaluates a foreign integer literal expression."""
    s = val_str.strip()
    return int(s) if DEC_INT.match(s) else eval_int(s, {})
