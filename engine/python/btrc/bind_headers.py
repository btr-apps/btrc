"""What the C and Objective-C headers of a binding declare. The C compiler that builds the program preprocesses them,
and tools/header-reader reads the text that it gives."""

import json
import os
import re
import subprocess
import tempfile
import tomllib
from dataclasses import replace
from pathlib import Path

from . import tools
from .bind_shared import check_bind, check_lit
from .conventions import (BindingError, Convention, MissingHeader, RawConst, RawFunc, RawParam, RawType, RawTypeRef,
                          RawUnit)
from .toolchain import answered

FOUND = {"RawConst": RawConst, "RawFunc": RawFunc, "RawParam": RawParam, "RawType": RawType, "RawTypeRef": RawTypeRef}
MANIFEST = "btrc.toml"  # the name of the lines that include the headers
VALUES = "btrc values"  # and of the lines after them, one for each macro that is asked for
ASKED = re.compile(rb'__has_include(?:_next)?\s*\(\s*[<"]([^>"\n]+)[>"]')
NAMED = re.compile(rb'(?:__has_)?(?:include|include_next|import)\s*\(?\s*[<"]([^>"\n]+)[>"]')
FAILED = re.compile(r"\b(?:fatal )?error: ")
MISSING = re.compile(r"file not found|No such file or directory")
SEARCH = "search starts here:\n"
FOLDER = re.compile(r"^ (/.*?)( \(framework directory\))?$", re.MULTILINE)
FORBIDDEN_DECL = re.compile(r"^[ \t]*#[ \t]*(?:include|include_next|import|embed|line)\b", re.MULTILINE)


def declared(each: dict):
    """One object of a tool's answer, which says of which kind it is."""
    return FOUND.get(each.pop("is", ""), dict)(**each)


def ask(conv: Convention, name: str, *parts: bytes) -> list[bytes]:
    """The answer of a tool that reads declarations."""
    try:
        return tools.ask(conv.store, name, *parts)
    except tools.Refused as error:
        raise BindingError(": ".join(error.args)) from None


class Rows(dict):
    """The declarations of one kind by their names, each as the tool wrote it until something asks for it."""

    def __init__(self, text: bytes):
        super().__init__(line.split("\t", 1) for line in text.decode().split("\n")[:-1])

    def __getitem__(self, name: str):
        if type(row := super().__getitem__(name)) is str:
            row = self[name] = json.loads(row, object_hook=declared)
        return row

    def get(self, name: str, other=None):
        return self[name] if name in self else other

    def values(self) -> list:
        return [self[name] for name in self]

    def items(self) -> list[tuple]:
        return [(name, self[name]) for name in self]


def sdk_folders(conv: Convention, role: str) -> list[Path]:
    """The folders of `$SDKROOT` with headers, or with frameworks."""
    root = Path(sdk).resolve() if (sdk := os.environ.get("SDKROOT")) else None
    return [p for each in conv.syntax.get(role, ()) if root and (p := (root / each).resolve()).is_dir()
            and p.is_relative_to(root)]


def sdk_flags(conv: Convention, cc: list[str], is_sdk: bool = True) -> list[str]:
    """What tells a compiler for another system where the headers in `$SDKROOT` are, and the ones that come with any
    compiler, such as stddef.h."""
    basic = subprocess.run([*cc, "-print-file-name=include"], capture_output=True, text=True).stdout.strip()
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
    first = [*conv.syntax["before_headers"], *(f"#undef {name}\n" for name in only_here),
             *(conv.syntax["include_if_there"][0].format(name=name) for name in header)]
    return "".join([*first, *(f"#undef {name}\n#define {name} {word}\n" for name, word in shown.items())])


def rows(path: str) -> dict[str, str]:
    """What `btrc-build bind` wrote: a library's declarations, one for each name."""
    try:
        found = {name: str(row) for name, row in tomllib.loads(Path(path).read_text()).items()}
    except ValueError as err:
        raise BindingError(f"{Path(path).name}: {err}") from None
    if any(map(FORBIDDEN_DECL.search, found.values())):
        raise BindingError(f"{Path(path).name}: forbidden preprocessor directive in declarations")
    return found


def includes(conv: Convention, files: list[tuple[str, bool, str]]) -> str:
    """The lines of a C file that include these headers, each with whether it is one of the system. A file with a path
    has declarations, and stands there itself: the first line of it is a comment."""
    text = ""
    for line, (name, is_sdk, path) in enumerate(files, 1):
        if path:
            text += "\n".join([f'#line 2 "{check_lit(name, "file")}"', *rows(path).values(),
                               f'#line {line + 1} "{MANIFEST}"\n'])
        else:
            text += conv.syntax["include_system" if is_sdk else "include_own"][0].format(
                name=check_lit(name, "header", "<>" if is_sdk else "")) + "\n"
    return text


class Source:
    """What the compiler makes of `text`, the start of a C file. `names` are macros whose values are asked for.
    `folders` are where the compiler looks for a header, each with whether it has frameworks, and `error` is its first
    one. The tool says what is in `files`, and in `included`: each header as the compiler names it, after the one that
    includes it."""

    def __init__(self, conv: Convention, text: str, names: list[str] = (), language: str = "c"):
        ends, self.included, self.files = "".join(f'"{VALUES}:{name}" {name}\n' for name in names), [], []
        whole = f'{words(conv)}#line 1 "{MANIFEST}"\n{text}\n' + (f'#line 1 "{VALUES}"\n{ends}' if ends else "")
        # Not through a pipe: the compiler prints before it reads. With many open pipes, macOS says that one can take
        # more when it can't, and then this process and the compiler wait for each other.
        with tempfile.TemporaryFile() as given:
            given.write(whole.encode())
            given.seek(0)
            ran = answered(subprocess.run([*conv.command, "-v", "-E", "-dD", "-dI", "-x", language, "-"], stdin=given,
                                          env={**os.environ, "LC_ALL": "C"}, capture_output=True, cwd="/"))
        said = ran.stderr.decode(errors="replace")
        errors = [line for line in said.splitlines() if FAILED.search(line)]
        self.text, self.error = ran.stdout, "" if ran.returncode == 0 else next(
            (line for line in errors if not ends or not line.startswith(VALUES + ":")), "" if errors else said)
        # GCC attributes an unfinished call to the last line. Ignore probe errors only if the header alone is valid.
        if ends and ran.returncode and not self.error:
            self.error = Source(conv, text, language=language).error
        self.folders = [(Path(path), bool(framework)) for path, framework in FOLDER.findall(said.partition(SEARCH)[2])]


def request(conv: Convention, ranges: dict[str, tuple[int, int]], bool_type: str, **more) -> bytes:
    """What the tool has to know of a convention."""
    return json.dumps({
        "syntax": conv.syntax, "types": conv.type_maps, "modes": conv.rules_of("mode"), "flag": bool_type,
        "texts": conv.rules_of("const_macro"), "ranges": {
            name: [low < 0, (high - low).bit_length()] for name, (low, high) in ranges.items()}, **more}).encode()


def types_of(names: list[str], conv: Convention) -> list[RawTypeRef]:
    """The types of C that a manifest writes."""
    [found] = ask(conv, "header-reader", request(conv, {}, "", names=names))
    found = found.decode().split("\n")
    for name, row in zip(names, found):
        check_bind(not row, f"'{name}' isn't the name of a C type")
    return [json.loads(row, object_hook=declared) for row in found[:-1]]


def read_files(conv: Convention, files: list[tuple[str, bool, str]], wanted: set[str], named: set[str],
               seen: list[Source], ranges: dict, bool_type: str,
               statements: dict | None = None) -> tuple[Convention, RawUnit]:
    """Reads the headers of a binding as its C file includes them. If one isn't C, or doesn't have what is `wanted`, all
    are read as Objective-C too. `named` are macros that a value may be. `seen` gets the sources that were read, and
    `statements` the tokens of each name's declaration, with `struct x` for a tag."""
    names, stands_here = [name for name in wanted | named if name.isidentifier()], any(path for *_, path in files)
    is_c = stands_here or not conv.syntax.get("objc_interface")  # what `btrc-build bind` wrote is C

    def source(left: list, language: str = "c") -> Source:
        seen.append(Source(conv, includes(conv, left), names, language))
        return seen[-1]

    def read(*sources: Source) -> tuple[dict, list]:
        # The tool itself uses functions of C, and it can't read their declarations before it's built.
        if stands_here and os.environ.get("BTRC_TOOL") and (known := Path(files[0][2]).with_suffix(".rows")).is_file():
            macros = dict(re.findall(r"(?m)^#define (\w+) ?(.*)", sources[0].text.decode()))
            held = [f"{name}={body}" for name, body in macros.items()]
            return {"included": [[]], "macros": macros, "held": held}, [known.read_bytes()]
        found, *kinds = ask(conv, "header-reader", asked, *(each.text for each in sources))
        found = json.loads(found)
        for each, included in zip(sources, found["included"]):
            real = {path: Path(path).resolve() for pair in included for path in pair if path}
            each.included = [(real.get(by), os.path.normpath(path)) for by, path in included]
            each.files = [*dict.fromkeys(real[path] for _, path in included)]
        return found, kinds

    asked = request(conv, ranges, bool_type, header="", stated=statements is not None, divided=not is_c)
    left, others, text = list(files), [], source(files)
    while lines := (found := read(text))[0].get("lines") or ([] if is_c or not text.error else range(1, len(left) + 1)):
        others += [each for line, each in enumerate(left, 1) if line in lines]
        left = [each for line, each in enumerate(left, 1) if line not in lines]
        text = source(left)
    if not text.error and not is_c and (others or wanted.difference(*map(Rows, found[1]))):
        found = read(text, full := source(files, "objective-c"))
        text = full if full.error else text
    if text.error:
        raise (MissingHeader if MISSING.search(text.error) else BindingError)(text.error)
    said, kinds = found
    unit = RawUnit(*map(Rows, kinds[:5]), macros=frozenset(said["macros"]))
    if hidden := wanted.intersection(said.get("hidden", ())):
        raise BindingError(f"'{min(hidden)}' is local to an Objective-C header")
    unit.c_included_paths = {path for _, path in said["included"][0]} | ({None} if stands_here else set())
    unit.extends, unit.classes, unit.objc_types = (
        said.get("extends", {}), {*said.get("classes", ())}, {*said.get("objc_types", ())})
    unit.objc_headers = {(name, is_sdk) for name, is_sdk, _ in others}
    unit.functions |= {name: fn for name in wanted if "." in name and (fn := unit.message(name)) is not None}
    if statements is not None:
        statements.update(*(Rows(each).items() for each in kinds[5:]))
    # A type with one of the compiler's macros in `when` is `then` there.
    types = {name: {**each, "to": each["then"]} if each.get("when") in said["held"] else each
             for name, each in conv.type_maps.items()}
    has = {**conv.syntax, "predefined": tuple(said["macros"])}  # what the compiler really has
    return replace(conv, syntax=has, type_maps=types), unit
