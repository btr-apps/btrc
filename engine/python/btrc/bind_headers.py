"""What the C and Objective-C headers of a binding declare. The C compiler that builds the program preprocesses them,
and tools/binder reads the text that it gives."""

import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from . import tools
from .conventions import BindingError, Convention, MissingHeader, Surface
from .toolchain import answered

MANIFEST = "btrc.toml"  # the name of the lines that include the headers
VALUES = "btrc values"  # and of the lines after them, one for each macro that is asked for
ASKED = re.compile(rb'__has_include(?:_next)?\s*\(\s*[<"]([^>"\n]+)[>"]')
NAMED = re.compile(rb'(?:__has_)?(?:include|include_next|import)\s*\(?\s*[<"]([^>"\n]+)[>"]')
FAILED = re.compile(r"\b(?:fatal )?error: ")
MISSING = re.compile(r"file not found|No such file or directory")
SEARCH = "search starts here:\n"
FOLDER = re.compile(r"^ (/.*?)( \(framework directory\))?$", re.MULTILINE)
FORBIDDEN_DECL = re.compile(r"^[ \t]*#[ \t]*(?:include|include_next|import|embed|line)\b", re.MULTILINE)


def check_lit(val: str, what: str, forbid: str = "") -> str:
    """`val`, which has nothing that would end the literal that it goes into."""
    if any(ch in '"\\\n\r' + forbid or ord(ch) < 32 for ch in val):
        raise BindingError(f"unsafe character in emitted {what}")
    return val


def ask(conv: Convention, name: str, *parts: bytes) -> list[bytes]:
    """The answer of a tool that a binding needs."""
    try:
        return tools.ask(conv.store, name, *parts)
    except tools.Refused as error:
        raise BindingError(": ".join(error.args)) from None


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


def request(conv: Convention, surf: Surface, **more) -> bytes:
    """What the tool has to know of a convention, and what it's asked."""
    return json.dumps({
        "name": conv.name, "reader": conv.reader, "syntax": conv.syntax, "types": conv.type_maps, "rules": conv.rules,
        "handles": conv.handles, "system": conv.system, "modes": conv.rules_of("mode"), "ranges": {
            name: [low < 0, (high - low).bit_length()] for name, (low, high) in surf.ranges.items()},
        "texts": conv.rules_of("const_macro"), "flag": surf.part("module", "rawBool"), **more}).encode()


def read_files(conv: Convention, surf: Surface, files: list[tuple[str, bool, str]], wanted: set[str], named: set[str],
               seen: list[Source], **asked) -> tuple[dict, list[bytes]]:
    """What tools/binder answers about the headers of a binding, as its C file includes them: the module that is
    `asked` for, or what they declare. If one isn't C, or doesn't have what is `wanted`, all are read as Objective-C
    too. `named` are macros that a value may be. `seen` gets the sources that were read."""
    names, stands_here = [name for name in wanted | named if name.isidentifier()], any(path for *_, path in files)
    is_c = stands_here or not conv.syntax.get("objc_interface")  # what `btrc-build bind` wrote is C

    def source(left: list, language: str = "c") -> Source:
        seen.append(Source(conv, includes(conv, left), names, language))
        return seen[-1]

    def read(*sources: Source) -> tuple[dict, list[bytes]]:
        said, *parts = ask(conv, "binder", request(
            conv, surf, header="", divided=not is_c, stands=stands_here, wanted=sorted(wanted),
            others=[each[:2] for each in others], broken=any(each.error for each in sources), **asked),
            *(each.text for each in sources))
        said = json.loads(said)
        for each, included in zip(sources, said["included"]):
            real = {path: Path(path).resolve() for pair in included for path in pair if path}
            each.included = [(real.get(by), os.path.normpath(path)) for by, path in included]
            each.files = [*dict.fromkeys(real[path] for _, path in included)]
        if "refused" in said:
            raise BindingError(said["refused"])
        return said, parts

    left, others, text = list(files), [], source(files)
    while lines := (found := read(text))[0].get("lines") or ([] if is_c or not text.error else range(1, len(left) + 1)):
        others += [each for line, each in enumerate(left, 1) if line in lines]
        left = [each for line, each in enumerate(left, 1) if line not in lines]
        text = source(left)
    if found[0].get("more"):
        found = read(text, full := source(files, "objective-c"))
        text = full if full.error else text
    if text.error:
        raise (MissingHeader if MISSING.search(text.error) else BindingError)(text.error)
    return found
