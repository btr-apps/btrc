"""Reads a C header that a test has as text.

    reader = HeaderReader(conventions["windows"])
    reader.read_text("BOOL WINAPI CloseHandle(HANDLE h);")

The macros that a system's own headers define, such as WINAPI, have the definition here that they have there.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import replace
from functools import cache, partial

import real_headers

from btrc import bind_c, bind_eval, bind_pp, bind_scan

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


def eval_int(expr: str, known: dict, cast_types=frozenset(), cast_ranges=None, drop_quals=frozenset()) -> int | None:
    """The value of a constant expression of C, without its type."""
    found = bind_eval.eval_int_typed(expr, known, cast_types, cast_ranges, drop_quals)
    return None if found is None else found[0]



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


class HeaderReader(bind_c.CReader):
    """The binder's reader, for text in place of files."""

    def read_text(self, text: str, logical: str = "<memory>", names: list[str] | None = None) -> HeaderReader:
        """Reads a header with the values of the macros in `names`, or of all of its own that take no parameters."""
        is_c = self.conv.syntax_union(*bind_c.OBJC).isdisjoint(bind_eval.C_TOKEN.findall(text))
        convention = self.conv
        if not is_c and convention.command[0] == "cc":
            convention = replace(convention, command=(*objc_compiler(), *convention.command[1:]))
        if "#include <" in text and "-nostdinc" in convention.command:  # it has the folders of no system yet
            convention = replace(convention, command=(*convention.command, *bind_scan.sdk_flags(convention, "cc")))
        source = partial(bind_pp.Source, convention, language="c" if is_c else "objective-c", logical=logical)
        if names is None:
            names = [name for name, macro in source(text).macros.items()
                     if macro[0] is None and macro[2] and name in DEFINED.findall(text)]
        return self.read(source(with_macros(text), names), logical)
