"""The preprocessor of the C reader (C11 6.10): which lines of the headers count, and in which order.

It decides every condition with the macros that are defined at its line and follows every include, as the C compiler
does. What a compiler defines by itself is data of the target, so a binding is the same on every host.
"""

from __future__ import annotations

import re
from functools import partial
from pathlib import Path

from .bind_eval import MAX_NESTING, MAX_TOKENS, eval_int_typed, parse_char_lit
from .bind_scan import C_TOKEN, header_places, matched_close, strip_comments
from .conventions import BindingError, Convention, MissingHeader
from .store import digest

DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*([A-Za-z_]\w*)?[ \t]*(.*)$", re.MULTILINE)
INC_ARG = re.compile(r'^[<"]([^>"]+)[>"]')
DEFINITION = re.compile(r"^([A-Za-z_]\w*)(?:\(([^)]*)\))?(.*)$")
PARAMETER = re.compile(r"\w+(?:\s*\.\.\.)?|\.\.\.")
SPACED = re.compile(rf"(\s?)({C_TOKEN.pattern})")
PRAGMA = re.compile(r'(\w+)(?:\s*\(\s*"(\w+)"\s*\))?')
PLAIN = re.compile(r"\b__(\w+)__\b")
VARIADIC, OPTIONAL = "__VA_ARGS__", "__VA_OPT__"
LEFT = "\0"  # ends a name that stays as it is from then on: that of a macro in its own expansion (C11 6.10.3.4p2)
UNKNOWN = '"?"'  # the answer to a question, which has no value either
LIMIT = f"a macro takes more than {MAX_TOKENS} steps"  # stands for its text, and has no value
ASKS = ("pp_defined", "pp_has_include", "pp_has_include_next")
ROLES = (*ASKS, "pp_if", "pp_ifdef", "pp_ifndef", "pp_elif", "pp_elifdef", "pp_elifndef", "pp_else", "pp_endif",
         "pp_include", "pp_include_next", "pp_define", "pp_undef", "pp_pragma", "pp_error", "pp_push", "pp_pop",
         "pp_number")
NO_MEANING = re.compile(r"(pp|has)_|(bare_)?ignored$")  # the roles of words that aren't kept if they are macros
MAX_DEPTH = 200  # of one include in another, as in GCC


class Apart(str):
    """A token with a space before it, which `#` keeps."""

    __slots__ = ()


def tokens(text: str) -> list[str]:
    return [Apart(tok) if space else tok for space, tok in SPACED.findall(text.lstrip())]


def placed(at: str, toks: list[str]) -> list[str]:
    """`toks` in the place of the token `at`: with a space before them if it has one."""
    return [(Apart if at.__class__ is Apart else str)(toks[0]), *toks[1:]] if toks else toks


def arguments(toks: list[str], most: int) -> list[list[str]]:
    """The arguments of a macro's call. Only parentheses keep a comma from ending one, except for the last of `most`."""
    out, depth = [[]], 0
    for tok in toks:
        depth += (tok == "(") - (tok == ")")
        if tok == "," and not depth and len(out) != most:
            out.append([])
        else:
            out[-1].append(tok)
    return out


def fill(body: list[str], args: dict[str, list[str]], full: dict[str, list[str]]) -> list[str]:
    """The body of a macro with its arguments: as they were written beside `##` and after `#`, else expanded."""
    out, join = [], False
    while OPTIONAL in body:  # what is in its parentheses counts if there are more arguments
        at = body.index(OPTIONAL)
        end = max(matched_close(body, at + 1, "(", ")"), at + 1)
        body = [*body[:at], *(body[at + 2:end - 1] if full.get(VARIADIC) else ()), *body[end:]]
    for i, tok in enumerate(body):
        if tok == "##" or (tok == "#" and body[i + 1:i + 2] and body[i + 1] in args):
            if body[max(i - 1, 0):i + 2] == [",", "##", VARIADIC]:  # joins nothing, and drops the `,` before nothing
                del out[len(out) - (not args[VARIADIC]):]
            else:
                join = tok == "##"
            continue
        if tok in args and body[max(i - 1, 0):i] == ["#"]:
            text = "".join(" " * (each.__class__ is Apart) + each for each in args[tok]).lstrip().replace(LEFT, "")
            part = ['"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'] if LIMIT not in text else [LIMIT]
        else:
            part = (args if join or body[i + 1:i + 2] == ["##"] else full).get(tok, [tok]) or [""]
        out += (placed(out[-1], [(out.pop() + part[0]).replace(LEFT, ""), *part[1:]]) if join and out
                else placed(tok, part))
        join = False
    return [tok for tok in out if tok]


def take_call(todo: list, hidden: set[str]) -> list[str]:
    """Takes the `( ... )` that comes next off the end of `todo`, and the ends of the macros that it goes over."""
    at, level = len(todo), 0
    while at:
        at -= 1
        if todo[at].__class__ is not tuple:
            level += (todo[at] == "(") - (todo[at] == ")")
            if level <= 0:
                break
    call = todo[at:][::-1]
    if level or not call or call[-1] != ")":
        return []
    del todo[at:]
    hidden.difference_update(each[0] for each in call if each.__class__ is tuple)
    return [each for each in call if each.__class__ is not tuple]


class Values(dict):
    """Macros that are a constant expression in parentheses, each with its value in C, which stands for its text.

    A macro has a value until it changes, or one that it uses does. So a value is worked out once for each change.
    """

    def __init__(self):
        self.users = {}

    def keep(self, name: str, macros: dict, toks: list[str]) -> list[str]:
        """What stands for `toks`, all that `name` expands to: the value if there is one of the same type."""
        for used in filter(str.isidentifier, macros[name][1]):  # one without a value too, since others use it
            self.users.setdefault(used, set()).add(name)
        value = eval_int_typed(toks, {}) if matched_close(toks, 0, "(", ")") == len(toks) else None
        if value is None or value[1] < 0:  # how wide a `long` is depends on the target
            return toks
        short = ["(", *["-"][:value[0] < 0], f"{abs(value[0])}{('', 'u', 'LL', 'ULL')[value[1]]}", ")"]
        if eval_int_typed(short, {}) != value:
            return toks
        self[name] = short
        return short

    def forget(self, name: str) -> None:
        todo = [name]
        while todo:
            self.pop(name := todo.pop(), None)
            todo += self.users.pop(name, ())


def expand(toks: list[str], macros: dict, hidden: frozenset[str] = frozenset(), depth: int = 0,
           values: Values | None = None) -> list[str]:
    """`toks` with each macro of `macros` replaced by its body and arguments (C11 6.10.3).

    A question to the compiler, such as `__has_attribute(x)`, has the function that answers it as its parameters.
    A macro inside its own expansion stays as it is.
    So does a use that doesn't fit the macro's parameters.
    `todo` has the tokens to come, last one first, and a tuple where the expansion of the macro in it ends.
    `values` gets what is a constant, and not in an argument, whose text can matter. A macro with a call in it isn't
    kept, since what a call gives can depend on where it stands.
    """
    if macros.keys().isdisjoint(toks) or depth > MAX_NESTING:
        return toks if depth <= MAX_NESTING else [LIMIT]
    out, todo, inside, begin, floor, steps, called = [], toks[::-1], set(hidden), 0, 0, 0, -1
    while todo:
        name, steps = todo.pop(), steps + 1
        if name.__class__ is tuple:
            name, at = name
            inside.discard(name)
            if values is not None and at > called:
                out[at:] = values.keep(name, macros, out[at:])
            continue
        if values and name in values:
            out += values[name]
            continue
        if name not in macros:
            out.append(name)
            continue
        if len(inside) == len(hidden):
            begin, steps = len(out), 0
        elif steps > MAX_TOKENS:
            out[begin:] = [LIMIT]
            del todo[floor:]
            inside = set(hidden)
            continue
        if name in inside:
            out.append(name.__class__(name + LEFT))
            continue
        params, body = macros[name][:2]
        if params is not None:
            call, called = take_call(todo, inside), len(out)
            if callable(params):
                if not call and todo and todo[-1].__class__ is not tuple:  # `defined NAME`
                    call = ["(", todo.pop(), ")"]
                out.append(params("".join(call[1:-1]).replace(LEFT, "")) if call else name)
                continue
            most = len(params) if VARIADIC in params else 0
            args = arguments(call[1:-1], most) if params or len(call) > 2 else []
            args += [[]] * (len(args) == most - 1)
            if not call or len(args) != len(params):
                out += [name, *call]
                continue
            full = [expand(arg, macros, frozenset(inside), depth + 1) for arg in args]
            body = fill(body, dict(zip(params, args)), dict(zip(params, full)))
        elif "##" in body:
            body = fill(body, {}, {})
        if len(inside) == len(hidden):
            floor = len(todo)
        inside.add(name)
        if not body and todo and name.__class__ is Apart and todo[-1].__class__ is str:
            todo[-1] = Apart(todo[-1])
        todo += [(name, len(out)), *placed(name, body)[::-1]]
    return out if depth or LEFT not in "".join(out) else [tok.rstrip(LEFT) for tok in out]


class Preprocessor:
    """Reads headers as one C file includes them, one after the other.

    `toks` are the tokens of the lines that count. `marks` say where a header starts ("enter") and ends ("leave").
    `macros` has the parameters and the body of each macro, and the header that defines it by name and by path. `shown`
    has the ones to replace in a declaration: not those that a convention gives a meaning to.
    """

    def __init__(self, conv: Convention, search_dirs: list[Path] = (), quote_dirs: list[Path] = ()):
        self.conv, self.search_dirs, self.quote_dirs = conv, list(search_dirs), list(quote_dirs)
        self.named = frozenset(conv.type_maps) | conv.syntax_union(
            *(role for role in conv.syntax if not NO_MEANING.match(role))) | {
            name for rule in (*conv.rules_of("handle_macro"), *conv.rules_of("const_macro"))
            for name in rule.get("macros", rule.get("macro", "")).split(",")}
        self.macros, self.values, self.once, self.places, self.place = {}, Values(), set(), {}, ("", None)
        self.shown = {word: (None, [rule["word"]], "", None) for rule in conv.rules_of("spelling")
                      for word in rule["words"].split(",")}
        self.files, self.missing, self.children, self.parents, self.roots, self.pushed = {}, {}, {}, {}, {}, {}
        self.roles = {word: role for role in ROLES for word in conv.syntax_set(role)}
        self.s_once = conv.syntax_set("pp_once")
        self.toks, self.marks, self.counted, self.open, self.unsure = [], [], 0, 0, ""
        self.own = {name: rule["text"] for rule in conv.rules_of("compiler_header")
                    for name in rule["header"].split(",")}
        answers = {name: {} for name in conv.syntax_set("pp_asks")}
        for name, equals, value in (each.partition("=") for each in conv.syntax.get("pp_true", ())):
            ask, _, about = name.partition("(")
            if ask in answers:
                answers[ask][about[:-1]] = value or "1"
            else:
                self._define(f"{name} {value if equals else 1}")
        for ask, here in answers.items():
            known = {name: value or "1" for name, _, value in (
                each.partition("=") for each in conv.syntax.get(ask.strip("_"), ()))}
            self.macros[ask] = self.shown[ask] = partial(self._has, ask, {**known, **here}), [], "", None
        for name in conv.syntax_union(*ASKS):
            self.macros[name] = partial(self._says, self.roles[name]), [], "", None
        self.place = "<memory>", None

    def take(self) -> tuple[list[str], list[tuple[int, str, object]]]:
        """The tokens and the marks of what was read since the last time."""
        made = self.toks, self.marks
        self.toks, self.marks, self.counted, self.open = [], [], 0, 0
        return made

    def read(self, logical: str, path: Path, depth: int = 0) -> None:
        """Reads a header as an `#include` of it does."""
        here = path.resolve()
        if here in self.once:
            return
        if depth > MAX_DEPTH:
            raise BindingError("E0144", f"{logical}: more than {MAX_DEPTH} headers include one another")
        data = here.read_bytes()
        self.files[here] = digest(data)
        self.roots.setdefault(here, path.parents[:logical.count("/") + 1][-1].resolve())
        outer, self.place = self.place, (logical, here)
        self._edge("enter", self.place)
        self.text(data.decode(errors="replace"), here, depth)
        self.text(self.own.get(logical, ""))
        self._edge("leave", None)
        self.place = outer

    def text(self, text: str, here: Path | None = None, depth: int = 0) -> None:
        """Reads the lines of a header."""
        parts, live, outer = [*DIRECTIVE.split(strip_comments(text)), "", ""], True, []
        for nth, (code, word, rest) in enumerate(zip(parts[::3], parts[1::3], parts[2::3])):
            if live and code:
                self.unsure = ""
                self.toks += expand(tokens(code), self.shown, values=self.values)
                if self.unsure:
                    raise BindingError("E0144", f"{self.place[0]}: {self.unsure}")
            role, rest, self.line = self.roles.get(word), rest.strip(), (text, nth)
            if role in ("pp_if", "pp_ifdef", "pp_ifndef"):
                outer.append((live, holds := live and self._holds(role, rest)))
                live = holds
            elif role in ("pp_elif", "pp_elifdef", "pp_elifndef", "pp_else") and outer:
                before, done = outer[-1]
                live = before and not done and (role == "pp_else" or self._holds(role.replace("el", ""), rest))
                outer[-1] = before, done or live
            elif role == "pp_endif" and outer:
                live = outer.pop()[0]
            elif not live:
                continue
            elif role == "pp_define" and DEFINITION.match(rest):
                self._define(rest)
            elif role == "pp_undef" and rest:
                self._set(C_TOKEN.findall(rest)[0], None, None)
            elif role in ("pp_include", "pp_include_next"):
                self._include(word, rest, here, depth)
            elif role == "pp_error":
                raise BindingError("E0144", f"{self.place[0]}: the header stops at '#{word} {rest}'")
            elif role == "pp_pragma" and (pragma := PRAGMA.match(rest)):
                role, name = self.roles.get(pragma[1]), pragma[2]
                if pragma[1] in self.s_once and here is not None:
                    self.once.add(here)
                elif role == "pp_push" and name:
                    self.pushed.setdefault(name, []).append((self.macros.get(name), self.shown.get(name)))
                elif role == "pp_pop" and self.pushed.get(name):
                    self._set(name, *self.pushed[name].pop())

    def _define(self, text: str) -> None:
        """Takes what follows `#define`."""
        name, params, body = DEFINITION.match(text).groups()
        body = tokens(body)
        if params is not None:
            params = PARAMETER.findall(params)
            if params and params[-1].endswith("..."):  # GNU C lets the rest have a name: `args...`
                rest, params[-1] = params[-1].rstrip(". \t"), VARIADIC
                body = [VARIADIC if tok == rest else tok for tok in body]
            params = tuple(params)
        macro = params, body, *self.place
        self._set(name, macro, self.shown.get(name) if name in self.named else macro)

    def _set(self, name: str, *entries: tuple | None) -> None:
        """Gives a macro its entries in `macros` and `shown`, or takes them away."""
        for table, macro in zip((self.macros, self.shown), entries):
            table.pop(name, None) if macro is None else table.update({name: macro})
        self.values.forget(name)

    def _edge(self, kind: str, value) -> None:
        """Marks where a header starts or ends. A statement goes on there only if a bracket is still open."""
        new = self.toks[self.counted:]
        self.open += sum(map(new.count, "([{")) - sum(map(new.count, ")]}"))
        if new and self.open <= 0:
            self.toks.append(";")
        self.counted = len(self.toks)
        self.marks.append((self.counted, kind, value))

    def _include(self, word: str, rest: str, here: Path | None, depth: int) -> None:
        name, path = self._find(rest, here, self.roles[word] == "pp_include_next")
        if path is None and name not in self.own:
            raise MissingHeader("E0144", f"{self.place[0]}: there's no header for '#{word} {rest}'")
        if path is None:
            return self.text(self.own[name])
        kid = path.resolve()
        if here is not None:
            self.children.setdefault(here, set()).add(kid)
            self.parents.setdefault(kid, set()).add(here)
        if word not in self.s_once or kid not in self.files:
            self.read(name, path, depth + 1)
        if word in self.s_once:
            self.once.add(kid)

    def _find(self, rest: str, here: Path | None, after: bool) -> tuple[str, Path | None]:
        """The header that an `#include` names, and where it is. `after` starts behind the place of this one."""
        if rest[:1] not in ("<", '"'):
            rest = "".join(expand(C_TOKEN.findall(rest), self.macros))
        if (arg := INC_ARG.match(rest)) is None:
            return rest, None
        name, near = arg[1], None if rest[0] == "<" or here is None else here.parent
        if (at := (name, near, here and here.parent, here if after else None)) not in self.places:
            places = header_places(name, rest[0] == "<", self.search_dirs, near, self.conv, self.quote_dirs, True, here)
            up = name.count("/")
            passed = [after and path.parents[up].resolve() == self.roots.get(here) for path, _ in places]
            first = passed.index(True) + 1 if any(passed) else 0
            found = next((i for i in range(first, len(places)) if places[i][0].is_file()), len(places))
            self.missing.update((path, None) for path, is_sdk in places[first:found] if not is_sdk)
            self.places[at] = places[found][0] if found < len(places) else None
        return name, self.places[at]

    def _holds(self, role: str, rest: str) -> bool:
        """Whether the lines after a condition count."""
        toks, out = C_TOKEN.findall(rest), []
        if role != "pp_if":
            return (toks[0] in self.macros if toks else False) == (role == "pp_ifdef")
        self.unsure = ""
        toks = expand(toks, self.macros)
        unsigned = not self.conv.syntax_set("pp_char_unsigned").isdisjoint(self.macros)
        for i, tok in enumerate(toks):
            if tok[0] == "'":
                wide = i > 0 and toks[i - 1].isidentifier()  # `L'a'` holds any character, and a plain one a `char`
                out += C_TOKEN.findall(f"({parse_char_lit(tok, wide or unsigned)})")
                continue
            if tok == UNKNOWN:
                out += C_TOKEN.findall("(1 / 0)")
                continue
            if tok.isidentifier():
                if toks[i + 1:i + 2] and toks[i + 1][0] == "'":
                    continue
                moves = self.macros.get(tok, ((), ()))[1:3] == ([tok], "")  # worth something else at each use
                tok = "0" if not moves else self._line(rest) if tok in self.conv.syntax_set("pp_line") else '""'
            number = tok.rstrip("uUlL")  # every integer here is as wide as they get (C11 6.10.1)
            out.append(number + "ULL"[tok.count("u") + tok.count("U") == 0:] if tok[0].isdigit() else tok)
        if (value := eval_int_typed(out, {}, max_nesting=MAX_TOKENS)) is None:
            why = LIMIT if LIMIT in toks else self.unsure
            raise BindingError("E0144", f"{self.place[0]}: cannot decide '#if {rest}'{why and ': ' + why}")
        return value[0] != 0

    def _line(self, rest: str) -> str:
        """The number of the line that has the condition `rest`. Without a value if it goes over more lines than one, or
        if the header gives its lines other numbers."""
        text, nth = self.line
        lines = text.split("\n")
        until = lambda count: DIRECTIVE.findall(strip_comments("\n".join(lines[:count]) + "\n*/"))
        low, high = 1, len(lines)
        while low < high:
            middle = (low + high) // 2
            low, high = (low, middle) if len(until(middle)) > nth else (middle + 1, high)
        plain = until(low)[nth][1].strip() == rest and not any(
            self.roles.get(word) == "pp_number" or not word and after.strip() for word, after in until(low))
        return str(low) if plain else '""'

    def _says(self, ask: str, name: str) -> str:
        """The answer to `defined` and to `__has_include`, which only a condition asks."""
        return str(int(name in self.macros if ask == ASKS[0] else self._find(name, self.place[1], ask == ASKS[2])[1]
                       is not None or ask == ASKS[1] and name[1:-1] in self.own))

    def _has(self, ask: str, known: dict[str, str], name: str) -> str:
        """The compiler's answer to a word of `pp_asks`. `known` has it for each name."""
        if ask in self.conv.syntax_set("pp_asks_macro"):
            name = "".join(expand(C_TOKEN.findall(name), self.macros))
        if (found := known.get(name) or known.get(PLAIN.sub(r"\1", name))) is None:
            self.unsure = f"what the compiler says to {ask}({name}) isn't known"
        return found or UNKNOWN
