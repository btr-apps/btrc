"""Reads a C header that a test has as text.

    reader = HeaderReader(conventions["windows"])
    reader.read_text("BOOL WINAPI CloseHandle(HANDLE h);")

The macros that a system's own headers define, such as WINAPI, have the definition here that they have there.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import replace
from functools import cache
from pathlib import Path

import real_headers
from bound import language
import shared_tools  # noqa: F401

from btrc import bind_headers, loader, tools
from btrc.conventions import BindingError, Convention, load_surface
from declared import RawUnit, Rows

MACROS = {
    "API_AVAILABLE(...)": "__attribute__((availability(macos,introduced=10.15)))",
    "AVAILABLE_MAC_OS_X_VERSION_10_6_AND_LATER": "__attribute__((availability(macosx,introduced=10.6)))",
    "CF_ASSUME_NONNULL_BEGIN": '_Pragma("clang assume_nonnull begin")',
    "CF_ASSUME_NONNULL_END": '_Pragma("clang assume_nonnull end")',
    "CF_AVAILABLE(_mac, _ios)": "__attribute__((availability(macosx,introduced=_mac)))",
    "CF_RETURNS_NOT_RETAINED": "__attribute__((cf_returns_not_retained))",
    "CF_RETURNS_RETAINED": "__attribute__((cf_returns_retained))",
    "CF_SWIFT_NAME(_name)": "__attribute__((swift_name(#_name)))",
    "CFSTR(cStr)": '((CFStringRef) __builtin___CFStringMakeConstantString("" cStr ""))',
    "CONST": "const",
    "DECLARE_HANDLE(name)": "struct name##__ { int unused; }; typedef struct name##__ *name",
    "DISPATCH_DECL(name)": "typedef struct name##_s *name##_t",
    "DISPATCH_NOESCAPE": "__attribute__((__noescape__))",
    "DISPATCH_TRANSPARENT_UNION": "__attribute__((__transparent_union__))",
    "FAR": "",
    "NS_ASSUME_NONNULL_BEGIN": '_Pragma("clang assume_nonnull begin")',
    "NS_ASSUME_NONNULL_END": '_Pragma("clang assume_nonnull end")',
    "NS_CONSUMED": "__attribute__((ns_consumed))",
    "NS_NOESCAPE": "__attribute__((noescape))",
    "NS_RETURNS_INNER_POINTER": "__attribute__((objc_returns_inner_pointer))",
    "NS_RETURNS_NOT_RETAINED": "__attribute__((ns_returns_not_retained))",
    "NS_RETURNS_RETAINED": "__attribute__((ns_returns_retained))",
    "NS_SWIFT_NAME(_name)": "__attribute__((swift_name(#_name)))",
    "STDMETHODCALLTYPE": "",
    "WINAPI": "",
    "__LONG32": "long",
    "__MINGW_EXTENSION": "__extension__",
    "__deprecated": "__attribute__((__deprecated__))",
    "__forceinline": "__inline__ __attribute__((__always_inline__))",
    "__int64": "long long",
    "__null_terminated": "",
    "__unused": "__attribute__((__unused__))",
    "interface": "struct",
}
KNOWN = "".join(f"typedef __{name.upper()}_TYPE__ {name}_t;\n" for name in (
    "size", *(f"{sign}int{bits}" for sign in ("", "u") for bits in (8, 16, 32, 64))))
# Attributes that a library has under a name of its own, as the tests call them.
OWN = {name: "__attribute__((__deprecated__))" for name in (
    "CUSTOM_ATTR", "EXTRA", "MY_ATTR", "MY_ATTR2", "MY_ATTR_FN(n)", "MY_CALLCONV", "MY_DEPRECATED", "MY_MACRO")}
DEFINED = re.compile(r"^[ \t]*#[ \t]*define[ \t]+(\w+)", re.MULTILINE)


MOST_TOKENS = 1 << 16  # of a macro whose value the tool works out
# The words by which a header is one of Objective-C.
OBJC = "objc_interface", "objc_protocol", "objc_class_fwd"
TOKEN = re.compile(  # C11 6.4, where a number is any run that starts like one, as the `10_15` of `__MAC_##version`
    r'@[A-Za-z_]\w*|[A-Za-z_]\w*|\.?[0-9](?:[eEpP][+-]|[\w.])*|'
    r'"(?:\\[^\n]|[^"\\\n])*(?:"|\\?(?:\n|$))|\'(?:\\[^\n]|[^\'\\\n])*(?:\'|\\?(?:\n|$))|'
    r'\.\.\.|\#\#|<<|>>|<=|>=|==|!=|&&|\|\||[^\s]')
OUTPUT = re.compile(r"(?m)^[ \t]*#.*$\n?")


def tokens(source: bind_headers.Source) -> list[str]:
    """The tokens of C that the compiler gives for a source."""
    text = source.text.decode(errors="replace").partition(f'# 1 "{bind_headers.VALUES}"')[0]
    return TOKEN.findall(OUTPUT.sub("", text))


def macros(source: bind_headers.Source) -> dict[str, tuple[list[str] | None, str]]:
    """The macros at the end of a source, each with its parameters and its body."""
    found: dict[str, tuple[list[str] | None, str]] = {}
    for change, name, is_call, parameters, body in re.findall(
            r"(?m)^#(define|undef) (\w+)(\(([^)]*)\))? ?(.*)$", source.text.decode(errors="replace")):
        found.pop(name, None)
        if change == "define":
            found[name] = parameters.split(",") if is_call else None, body
    return found


def spent() -> float:
    """The processor time of this process, of the compilers that it ran, and of the tools that are open, which read the headers."""
    own = os.times()
    seconds = own.user + own.system + own.children_user + own.children_system
    for process in tools.OPEN.values():
        if (stat := Path(f"/proc/{process.pid}/stat")).exists():
            seconds += sum(map(int, stat.read_text().rpartition(")")[2].split()[11:13])) / os.sysconf("SC_CLK_TCK")
        else:
            minutes, _, rest = subprocess.run(["ps", "-o", "time=", "-p", str(process.pid)], capture_output=True, text=True,
                                              check=True).stdout.strip().rpartition(":")
            seconds += int(minutes) * 60 + float(rest)
    return seconds


def ask(convention: Convention, request: bytes, *texts: bytes) -> list[bytes]:
    return bind_headers.ask(replace(convention, store=os.environ["BTRC_TOOL_STORE"]), "binder", request, *texts)


def eval_int(convention: Convention, expr: str, type_ranges: dict | None = None, long_bits: int = 0) -> int | None:
    """The value of a constant expression of C, without its type. `long` has the width that the convention gives it for
    `type_ranges`, or `long_bits`, or no known one."""
    if long_bits:
        of_long = {"unsigned long": {"to": "number"}, "long": {"to": "number"}}
        convention, type_ranges = replace(convention, type_maps=of_long), {"number": (0, (1 << long_bits) - 1)}
    text = f'# 1 "{bind_headers.MANIFEST}"\n#define VALUE {expr}\n# 1 "{bind_headers.VALUES}"\n"{bind_headers.VALUES}:VALUE" {expr}\n'
    unit = answered(convention, type_ranges or {}, "", "", text.encode())
    return int(unit.consts["VALUE"].value) if "VALUE" in unit.consts and unit.consts["VALUE"].value else None


def answered(convention: Convention, ranges: dict, bool_type: str, header: str, text: bytes) -> RawUnit:
    """What the tool finds in the output of a compiler."""
    request = json.loads(bind_headers.request(convention, load_surface(language()), header=header, stated=False, divided=False))
    request |= {"flag": bool_type, "ranges": {name: [low < 0, (high - low).bit_length()] for name, (low, high) in ranges.items()}}
    said, *kinds = ask(convention, json.dumps(request).encode(), text)
    said = json.loads(said)
    unit = RawUnit(*map(Rows, kinds), macros=frozenset(said["macros"]), parts=(text,))
    unit.c_included_paths = {None, *(path for _, path in said["included"][0])}
    return unit


def with_macros(text: str) -> str:
    """The header with a line in front for each macro of a system, or of OWN, that it uses and doesn't define."""
    words = set(re.findall(r"@?\w+", text)).difference(DEFINED.findall(text))
    return "".join(f"#define {macro} {to}\n" for macro, to in (MACROS | OWN).items() if macro.partition("(")[0] in words) + text


def compiles(convention, text: str) -> bool:
    """Whether the C compiler takes the header, behind the types of stdint.h."""
    return subprocess.run([*convention.command, "-fsyntax-only", "-x", "c", "-"], input=KNOWN + with_macros(text), text=True,
                          capture_output=True).returncode == 0


@cache
def objc_compiler() -> tuple[str, ...]:
    """GCC installations can have a C front end without an Objective-C one."""
    if subprocess.run(["cc", "-E", "-x", "objective-c", "-"], input=b"", capture_output=True).returncode == 0:
        return ("cc",)
    clang = shutil.which("clang") or next(real_headers.STORE.glob("*-clang-wrapper-*/bin/clang"), None)
    if clang:
        return (str(clang),)
    if tools := real_headers.zig():
        return str(tools[0]), "cc"
    raise RuntimeError("reading an Objective-C header needs an Objective-C compiler")


@cache
def own_ranges() -> dict[str, tuple[int, int]]:
    """The limits of btrc's whole numbers."""
    return {name: (each.lowest, each.highest) for name, each in loader.load(Path(__file__).resolve().parents[1] / "spec").types.items()
            if type(each.lowest) is int and type(each.highest) is int}


class HeaderReader:
    """The binder's reader, for text in place of files."""

    def __init__(self, conv: Convention, type_ranges: dict | None = None, bool_type: str = ""):
        self.conv, self.ranges, self.bool_type, self.unit = conv, type_ranges or own_ranges(), bool_type, RawUnit()

    def read_text(self, text: str, logical: str = "<memory>", names: list[str] | None = None) -> HeaderReader:
        """Reads a header with the values of the macros in `names`, or of all of its own that take no parameters."""
        is_c = self.conv.syntax_union(*OBJC).isdisjoint(TOKEN.findall(text))
        convention, language = self.conv, "c" if is_c else "objective-c"
        if not is_c and convention.command[0] == "cc":
            convention = replace(convention, command=(*objc_compiler(), *convention.command[1:]))
        if "#include <" in text and "-nostdinc" in convention.command:  # it has the folders of no system yet
            convention = replace(convention, command=(*convention.command, *bind_headers.sdk_flags(convention, ["cc"])))
        if names is None:
            own = DEFINED.findall(text)
            names = [name for name, (parameters, _) in macros(bind_headers.Source(convention, text, language=language)).items()
                     if parameters is None and name in own]
        self.source = bind_headers.Source(convention, with_macros(text), names, language)
        if self.source.error:
            raise BindingError(self.source.error)
        self.unit = answered(convention, self.ranges, self.bool_type, logical, self.source.text)
        return self
