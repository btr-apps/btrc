"""The text of a binding's headers, as the C compiler that builds the program preprocesses it."""

import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from .bind_shared import check_lit
from .bind_eval import C_TOKEN
from .conventions import BindingError, Convention

MANIFEST = "btrc.toml"  # the name of the lines that include the headers

DIRECTIVE = re.compile(r"^[ \t]*#(.*)\n", re.MULTILINE)
PLACE = re.compile(r' (\d+) "((?:\\.|[^"\\])*)"((?: \d)*)')
INCLUDE = re.compile(r'(?:include|include_next|import) *[<"]([^>"]+)[>"]')
DEFINITION = re.compile(r"define (\w+)(?:\(([^)]*)\))? ?(.*)")
PACK = re.compile(r"pragma pack *\(([^)]*)\)")
MARK = re.compile(r"^#.*", re.MULTILINE)  # gcc writes them around a value that a header of the system gives
ASKED = re.compile(rb'__has_include(?:_next)?\s*\(\s*[<"]([^>"\n]+)[>"]')
NAMED = re.compile(rb'(?:__has_)?(?:include|include_next|import)\s*\(?\s*[<"]([^>"\n]+)[>"]')
FAILED = re.compile(r"\b(?:fatal )?error: ")
SEARCH = "search starts here:\n"
FOLDER = re.compile(r"^ (/.*?)( \(framework directory\))?$", re.MULTILINE)
FORBIDDEN_DECL = re.compile(r"^[ \t]*#[ \t]*(?:include|include_next|import|embed|line)\b", re.MULTILINE)
VALUES = "btrc values"  # the name of the lines after the headers, one for each macro that is asked for


def words(conv: Convention) -> str:
    """Lines before the headers. A macro that says more to a reader than to the compiler, such as `_In_`, stays in the
    text, since a macro isn't expanded in its own expansion. The header that defines it comes first, and only once.
    The other spellings of a keyword become the one that the reader knows."""
    header = conv.syntax.get("words_header", ())
    kept = conv.syntax_union("sal_in", "sal_out", "sal_opt", "sal_in_reads", "sal_out_writes", "sal_bytes", "nullable",
                             "nonnull", "cf_enum") if header else ()
    shown = {**{name: name for name in sorted(kept)},
             **{each: rule["word"] for rule in conv.rules_of("spelling") for each in rule["words"].split(",")}}
    only_here = conv.syntax["only_here"] if "-nostdinc" in conv.command else ()  # the compiler is for another system
    first = [*(f"#undef {name}\n" for name in only_here),
             *(conv.syntax["include_if_there"][0].format(name=name) for name in header)]
    return "".join([*first, *(f"#undef {name}\n#define {name} {word}\n" for name, word in shown.items())])


def packing(said: str, now: int, before: list[tuple[str, int]]) -> int:
    """What the address of a field is at most a multiple of after `#pragma pack(said)`, or 0 for no limit. `before` has
    the limits that a later `pop` goes back to, each with the name it was given."""
    first, *more = said.replace(" ", "").split(",")
    name, number = next((each for each in more if not each.isdecimal()), ""), [first, *more][-1]
    if first == "push":
        before.append((name, now))
    elif first == "pop":
        at = max((at for at, each in enumerate(before) if name in ("", each[0])), default=None)
        if at is not None:
            now = before[at][1]
            del before[at:]
    return int(number) if number.isdecimal() else now if first else 0


def rows(path: str) -> list[str]:
    """What `btrc-build bind` wrote: a library's declarations, one for each name."""
    try:
        found = [*map(str, tomllib.loads(Path(path).read_text()).values())]
    except ValueError as err:
        raise BindingError(f"{Path(path).name}: {err}") from None
    if any(FORBIDDEN_DECL.search(line) for line in found):
        raise BindingError(f"{Path(path).name}: forbidden preprocessor directive in declarations")
    return found


def includes(conv: Convention, files: list[tuple[str, bool, str]]) -> str:
    """The lines of a C file that include these headers, each with whether it is one of the system. A file with a path
    has declarations, and stands there itself: the first line of it is a comment."""
    text = ""
    for line, (name, is_sdk, path) in enumerate(files, 1):
        text += "\n".join([f'#line 2 "{check_lit(name, "file")}"', *rows(path), f'#line {line + 1} "{MANIFEST}"', ""]
                          ) if path else conv.syntax["include_system" if is_sdk else "include_own"][0].format(
            name=check_lit(name, "header", "<>" if is_sdk else "")) + "\n"
    return text


class Source:
    """What the compiler makes of `text`, the start of a C file.

    `toks` are its tokens. `marks` say where a header starts ("enter") and ends ("leave"), and `parts` have the first
    and the last token of each line of `text` that includes one, and its number. `packs` has the limits that
    `#pragma pack` sets, each after the number of the first token that it is for. `macros` has the parameters and the
    body of each macro at the end, and the header that defines it by name and by path. `values` has what each macro of
    `names` stands for there. `folders` are where the compiler looks for a header, each with whether it has frameworks.
    `included` has each header as the compiler names it, after the one that includes it. `error` is the first one of
    the compiler.
    """

    def __init__(self, conv: Convention, text: str, names: list[str] = (), language: str = "c", logical: str = ""):
        self.toks, self.marks, self.parts, self.macros, self.included, self.packs = [], [], [], {}, [], [(0, 0)]
        ends = "".join(f'"{VALUES}:{name}" {name}\n' for name in names)
        header = f'{words(conv)}#line 1 "{MANIFEST}"\n{text}\n'
        whole = header + (f'#line 1 "{VALUES}"\n{ends}' if ends else "")
        # Not through a pipe: the compiler prints before it reads. With many open pipes, macOS says that one can take
        # more when it can't, and then this process and the compiler wait for each other.
        with tempfile.TemporaryFile("w+", encoding="utf-8") as given:
            given.write(whole)
            given.seek(0)
            ran = subprocess.run([*conv.command, "-v", "-E", "-dD", "-dI", "-x", language, "-"], stdin=given, cwd="/",
                                 env={**os.environ, "LC_ALL": "C"}, capture_output=True, encoding="utf-8",
                                 errors="replace")
        errors = [line for line in ran.stderr.splitlines() if FAILED.search(line)]
        self.error = "" if ran.returncode == 0 else next(
            (line for line in errors if not ends or not line.startswith(VALUES + ":")), "" if errors else ran.stderr)
        # GCC attributes an unfinished call to the last line. Ignore probe errors only if the header alone is valid.
        if ends and ran.returncode and not self.error:
            self.error = Source(conv, text, language=language, logical=logical).error
        self.folders = [(Path(path), bool(framework)) for path, framework in FOLDER.findall(
            ran.stderr.partition(SEARCH)[2])]
        output, _, ends = ran.stdout.partition(f'# 1 "{VALUES}"')
        each = MARK.sub("", ends).split(f'"{VALUES}:')[1:]
        self.values = {name: C_TOKEN.findall(body) for name, _, body in (one.partition('"') for one in each)}
        known = conv.syntax_union("assume_nonnull_begin", "assume_nonnull_end")
        parts, outer, place, name = DIRECTIVE.split(output), [], (logical, None), logical
        counted, level, first, before = 0, 0, 0, []
        for code, line in zip(parts[::2], [*parts[1::2], ""]):
            self.toks += C_TOKEN.findall(code)
            if (at := PLACE.match(line)) is not None and at[3] not in ("", " 3", " 3 4"):
                new = self.toks[counted:]
                level += sum(map(new.count, "([{")) - sum(map(new.count, ")]}"))
                if new and level <= 0:
                    self.toks.append(";")
                counted, enters = len(self.toks), at[3][1] == "1"
                if enters:
                    outer.append(place)
                    if at[2][0] != "<":
                        self.included.append((place[1], os.path.normpath(at[2])))
                    place = (None, None) if at[2][0] == "<" else (name, Path(at[2]).resolve())
                    first = counted if len(outer) == 1 else first
                else:
                    place = outer.pop()
                    if at[2] == MANIFEST:
                        self.parts.append((first, counted, int(at[1]) - 1))
                self.marks.append((counted, "enter" if enters else "leave", place))
            elif (at := INCLUDE.match(line)) is not None:
                name = at[1]
            elif (at := DEFINITION.match(line)) is not None:
                self.macros[at[1]] = None if at[2] is None else at[2].split(","), at[3], *place
            elif (at := PACK.match(line)) is not None:
                self.packs.append((len(self.toks), packing(at[1], self.packs[-1][1], before)))
            elif line.startswith("undef "):
                self.macros.pop(line[6:].strip(), None)
            elif "#" + line.rstrip() in known:
                self.toks.append("#" + line.rstrip())
        self.files = {place[1] for _, kind, place in self.marks if kind == "enter"} - {None}

    def having(self, words: frozenset[str]) -> set[int]:
        """The lines whose header has one of `words`."""
        return {line for first, last, line in self.parts if not words.isdisjoint(self.toks[first:last])}
