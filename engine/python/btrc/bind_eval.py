"""C11 constant-expression evaluator for foreign SDK headers (ISO C11 §6.3.1.8 & §6.4.4.1).

Tracks 32/64-bit integer width and target-dependent `long` width across unary/binary operators,
validated casts, character/FourCC literals, and macro/enum symbol tables without clang.
"""

from __future__ import annotations

import re

from .conventions import Convention, RawConst

EVAL_TOKEN = re.compile(
    r'@[A-Za-z_]\w*|[A-Za-z_]\w*|0[xX][0-9A-Fa-f]+[uUlL]*|0[bB][01]+[uUlL]*|[0-9]+[uUlL]*|'
    r'"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|\'(?:\\[^\n]|[^\'\\\n])*(?:\'|\\?(?:\n|$))|'
    r'\.\.\.|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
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


def match_str_macro(body: str, tok_rx, skip_bal, const_macros: dict[str, str]) -> tuple[str, str] | None:
    """Matches a C string-literal or `const_macro("...")` `#define` body into `(value, type_hint)`."""
    btoks = tok_rx.findall(body)
    is_str = lambda ts: bool(ts) and all(
        len(t) >= 2 and t[0] == '"' and t[-1] == '"' and (len(t) - 1 - len(t[:-1].rstrip("\\"))) % 2 == 0 for t in ts)
    if is_str(btoks):
        return body, "<cstr>"
    if (len(btoks) >= 4 and btoks[0] in const_macros and btoks[1] == "(" and btoks[-1] == ")"
            and skip_bal(btoks, 1, "(", ")") == len(btoks) and is_str(btoks[2:-1])):
        return " ".join(btoks[2:-1]), const_macros[btoks[0]]
    return None


PP_CMP = frozenset({"==", "!=", "<", ">", "<=", ">=", "+", "-", "*", "/", "%", "&", "|", "^", "<<", ">>"})


def eval_pp_cond(toks: list[str], s_true: frozenset[str], s_false: frozenset[str],
                 s_def: frozenset[str]) -> int:
    """3-valued Kleene evaluator for `#if`/`#elif` (`1` true, `-1` false, `0` unknown)."""
    pos, n = 0, len(toks)

    def atom(d: int = 0) -> int:
        nonlocal pos
        if pos >= n or d > 64:
            return 0
        t = toks[pos]
        if t == "!":
            pos += 1
            return -atom(d + 1)
        if t == "(":
            pos += 1
            v = parse_or(d + 1)
            if pos < n and toks[pos] == ")":
                pos += 1
            return v
        if t in s_def:
            pos += 1
            paren = pos < n and toks[pos] == "("
            pos += int(paren)
            sym = toks[pos] if pos < n else ""
            pos += int(pos < n) + int(paren and pos + 1 < n and toks[pos + 1] == ")")
            return 1 if sym in s_true else (-1 if sym in s_false else 0)
        pos += 1
        if pos < n and toks[pos] == "(":
            pos, val = _skip_parens(toks, pos), 0
        else:
            val = 1 if (t in s_true or t == "1") else (-1 if (t in s_false or t == "0") else 0)
        if pos < n and toks[pos] in PP_CMP:
            while pos < n and toks[pos] not in ("&&", "||", ")", "?", ":", ","):
                pos = _skip_parens(toks, pos) if toks[pos] == "(" else pos + 1
            return 0
        return val

    def parse_and(d: int = 0) -> int:
        nonlocal pos
        v = atom(d)
        while pos < n and toks[pos] == "&&":
            pos += 1
            r = atom(d)
            v = -1 if -1 in (v, r) else (1 if v == 1 and r == 1 else 0)
        return v

    def parse_or(d: int = 0) -> int:
        nonlocal pos
        v = parse_and(d)
        while pos < n and toks[pos] == "||":
            pos += 1
            r = parse_and(d)
            v = 1 if 1 in (v, r) else (-1 if v == -1 and r == -1 else 0)
        return v

    res = parse_or()
    return res if pos == n else 0


def eval_enum_body(toks: list[str], header: str, real, type_hint: str, cast_ranges: dict, enum_vals: dict,
                   consts: dict, resolve_fn, eval_fn, skip_bal, split_fn,
                   on_def=None) -> tuple[list, bool, list[str]]:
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
            if on_def is not None:
                on_def(nm)
            drop(nm)
        return [], True, names
    items, failed = [], False
    next_pair: tuple[int, int] | None = convert_enum_val(0, under_rng, True) if under_rng else (0, 0)
    for cur in chunks:
        vname = cur[0]
        if "=" in cur:
            tv = eval_fn(" ".join(cur[cur.index("=") + 1:]))
            cur_pair = (None if tv is None else convert_enum_val(tv[0], under_rng, True) if under_rng
                        else ((tv[0], 0) if -0x80000000 <= tv[0] <= 0x7FFFFFFF else tv))
        else:
            cur_pair = (convert_enum_val(next_pair[0], under_rng, False)
                        if under_rng else next_pair) if next_pair else None
        if on_def is not None:
            on_def(vname)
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
                if on_def is not None:
                    on_def(vn)
                drop(vn)
        else:
            for vn, vv in items:
                if enum_vals.get(vn) != (vv, ek):
                    enum_vals[vn] = (vv, ek)
                    if on_def is not None:
                        on_def(vn)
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
        return None if val is None else val & hi, (3 if hi == 0xFFFFFFFFFFFFFFFF else (1 if hi == 0xFFFFFFFF else 0))
    return None if val is None else (val - lo & hi - lo) + lo, 2 if hi > 0x7FFFFFFF else 0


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


def _parse_char_lit(tok: str) -> int | None:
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
    if not (1 <= len(vals) <= 4) or (len(vals) == 1 and vals[0] >= 128):
        return None
    val = int.from_bytes(vals, "big")
    return val - 0x100000000 if val >= 0x80000000 else val


def _parse_int_lit(tok: str, ul_w: int = -1) -> tuple[int, int] | None:
    if tok.startswith("'"):
        return None if (cv := _parse_char_lit(tok)) is None else (cv, 0)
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


def _wrap_int(val: int | None, k: int, strict: bool = False) -> tuple[int | None, int] | None:
    if val is None:
        return None, k
    if k == 0:
        return (val, 0) if -0x80000000 <= val <= 0x7FFFFFFF else None
    if k == 1:
        return val & 0xFFFFFFFF, 1
    if k == 2:
        return (val, 2) if -0x8000000000000000 <= val <= 0x7FFFFFFFFFFFFFFF else None
    if k == 3:
        return val & 0xFFFFFFFFFFFFFFFF, 3
    if k == -2:
        return None if (strict or val < 0 or val > 0xFFFFFFFF) else (val, -2)
    if k == -1:
        return None if (val < -0x80000000 or val > 0x7FFFFFFF) else (val, -1)
    return val, k


def eval_int_typed(expr: str | list[str], known: dict[str, int | tuple[int, int]],
                   cast_types: frozenset[str] = frozenset(),
                   cast_ranges: dict[str, tuple[int, int]] | None = None,
                   drop_quals: frozenset[str] = frozenset(),
                   int_macros: frozenset[str] = frozenset(),
                   size_ops: frozenset[str] = frozenset()) -> tuple[int | None, int] | None:
    """Evaluates C integer constant expressions with C11 §6.3.1.8 conversions and returns `(val, kind)`.

    Only the C compiler knows the size of a record or a pointer. What depends on one has a kind, and None for `val`.
    """
    toks = EVAL_TOKEN.findall(expr) if isinstance(expr, str) else expr
    if not toks or len(toks) > MAX_TOKENS:
        return None
    ul_rng = cast_ranges.get("__ul__") if cast_ranges else None
    ul_w = (-1 if not ul_rng else (64 if ul_rng[1] == 0xFFFFFFFFFFFFFFFF else (32 if ul_rng[1] == 0xFFFFFFFF else -1)))
    pos = 0

    def choice(depth: int) -> tuple[int, int] | None:
        nonlocal pos
        test = binary(0, depth)
        if test is None or toks[pos:pos + 1] != ["?"] or depth > MAX_NESTING:
            return test
        pos += 1
        yes = choice(depth + 1)
        if yes is None or toks[pos:pos + 1] != [":"]:
            return None
        pos += 1
        no = choice(depth + 1)
        if no is None:
            return None
        return _wrap_int(None if test[0] is None else (yes if test[0] else no)[0], _uac(yes[1], no[1]))

    def binary(rank: int, depth: int) -> tuple[int, int] | None:
        nonlocal pos
        lv = atom(depth)
        while lv is not None and pos < len(toks) and (own := RANKS.get(toks[pos], -1)) >= rank:
            op, pos = toks[pos], pos + 1
            rv = binary(own + 1, depth)
            if rv is None:
                return None
            k = lv[1] if op in ("<<", ">>") else _uac(lv[1], rv[1])
            if None in (lv[0], rv[0]):
                lv = None, 0 if op in LOGIC else k
                continue
            if op in ("<<", ">>") and (not 0 <= rv[0] < (64 if k in (2, 3) else 32)
                                       or (op == "<<" and k in (0, 2, -1) and lv[0] < 0)):
                return None
            if op in COMPARE or op in DIVIDE:  # what these give depends on the type that both operands take
                lv, rv = _wrap_int(lv[0], k), _wrap_int(rv[0], k)
                if lv is None or rv is None or (op in DIVIDE and rv[0] == 0):
                    return None
            lv = _wrap_int(int(OPERATORS[op](lv[0], rv[0])), 0 if op in LOGIC else k)
        return lv

    def scalar(words: list[str]) -> tuple[int, int] | None:
        return (cast_ranges or {}).get(" ".join(w for w in words if w not in drop_quals))

    def atom(depth: int) -> tuple[int, int] | None:
        nonlocal pos
        if pos >= len(toks) or depth > MAX_NESTING:
            return None
        t = toks[pos]
        if t in ("-", "+", "~", "!"):
            pos += 1
            if (t == "-" and pos < len(toks) and "u" not in toks[pos].lower()
                    and toks[pos].rstrip("lL") == "9223372036854775808"):
                pos += 1
                return -0x8000000000000000, 2
            if (v := atom(depth + 1)) is None:
                return None
            if v[0] is None or t == "!":
                return None if v[0] is None else int(v[0] == 0), 0 if t == "!" else v[1]
            return v if t == "+" else _wrap_int(-v[0] if t == "-" else ~v[0], v[1], True)
        if t in int_macros and toks[pos + 1:pos + 2] == ["("]:
            pos, t = pos + 1, "("
        if t == "(":
            end = _skip_parens(toks, pos)
            inner = toks[pos + 1:end - 1]
            if (inner and end < len(toks) and cast_types and all(w in cast_types for w in inner)
                    and not any(w in known for w in inner)):
                pos = end
                if (v := atom(depth + 1)) is None or (rng := scalar(inner)) is None:
                    return None
                return convert_c_const(v[0], rng)
            pos += 1
            v = choice(depth + 1)
            if v is None or pos >= len(toks) or toks[pos] != ")":
                return None
            pos += 1
            return v
        if t in size_ops and toks[pos + 1:pos + 2] == ["("]:
            start, pos = pos + 2, _skip_parens(toks, pos + 1)
            rng = scalar(toks[start:pos - 1])
            return None if rng is None else (rng[1] - rng[0]).bit_length() // 8, 3
        pos += 1
        if (lit := _parse_int_lit(t, ul_w)) is not None:
            return lit
        if t in known:
            kv = known[t]
            return kv if isinstance(kv, tuple) else (kv, 2 if (kv < -0x80000000 or kv > 0x7FFFFFFF) else 0)
        return None

    res = choice(0)
    return res if res is not None and pos == len(toks) else None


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
