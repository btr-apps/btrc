"""What the headers of Objective-C declare, also between the methods of a class, against what clang finds in them."""

import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import native_sdks
from declared import read
from native_macos import live_macos
from test_bindings_tags import Bindings

from btrc import bind_gen, conventions, loader

ROOT = Path(__file__).parent.parent
KINDS = {"FunctionDecl": ("functions",), "TypedefDecl": ("types",), "VarDecl": ("consts",), "EnumConstantDecl": ("consts",),
         "EnumDecl": ("types", "tags"), "RecordDecl": ("types", "tags")}
# Their values need the size of a struct, or don't fit into an int, so a binding can't have these enumerators.
NO_VALUE = ("kHFS", "kPEF", "cmOriginalProfileLocationSize", "cmCurrentProfileLocationSize", "kICFileSpecHeaderSize",
            "extendedBlock", "NSFontUnknownClass", "NSFontOldStyleSerifsClass", "NSFontTransitionalSerifsClass",
            "NSFontModernSerifsClass", "NSFontClarendonSerifsClass", "NSFontSlabSerifsClass", "NSFontFreeformSerifsClass",
            "NSFontSansSerifClass", "NSFontOrnamentalsClass", "NSFontScriptsClass", "NSFontSymbolicClass")


def declared(command: str, header: str) -> dict[str, set[str]]:
    """The names that clang has for each kind of declaration, without those that no binding can have: a `static` function of
    a header in Objective-C, a variable that is an array or a function pointer, and a struct that is only named."""
    found: dict[str, set[str]] = {kind: set() for kind in KINDS}
    said = subprocess.run([command, "-std=c11", "-x", "objective-c", "-fsyntax-only", "-fno-color-diagnostics", "-Xclang",
                           "-ast-dump", "-"], input=f"#include <{header}>\n", capture_output=True, text=True, check=True).stdout
    for line in said.splitlines():
        start = line.find("-") + 1
        kind = line[start:line.find(" ", start)]
        if kind not in KINDS or start != (4 if kind == "EnumConstantDecl" else 2):
            continue
        head, _, type = line.partition(" '")
        *words, name = head.rpartition("> ")[2].removesuffix(" definition").split()
        left_out = {"FunctionDecl": " static" in type, "VarDecl": "[" in type or "(*" in type,
                    "RecordDecl": not head.endswith(" definition")}
        if name.isidentifier() and name not in ("struct", "union", "enum") and "implicit" not in words and (
                not left_out.get(kind)):
            found[kind].add(name)
    return found


class InsideClasses(Bindings):
    def test_what_is_no_method_and_no_property_is_a_declaration_of_c(self):
        for around in ("@interface Page : Base\n{0}@end\n", "@interface Page (More) <Shown>\n{0}@end\n",
                       "@protocol Page <Shown>\n@optional\n{0}@required\n@end\n"):
            unit = self.read("apple", (
                "typedef signed char BOOL;\n@interface Base\n@end\n@protocol Shown\n@end\n@interface Page : Base\n@end\n"
                + around.format(
                    "- (int)first;\n"
                    "typedef enum PageKind : unsigned long PageKind;\n"
                    "enum PageKind : unsigned long { PageKindOld = 3, PageKindNew };\n"
                    "extern Base *_Nonnull const PageName;\n__attribute__((visibility(\"default\"))) - (int)second;\n"
                    "extern int page_count(Page *_Nonnull page) __attribute__((visibility(\"default\")));\n"
                    "struct PageSize { int wide, high; };\nenum { PageMost = 12 };\n"
                    "typedef int (^PageCheck)(Page *_Nonnull page);\n"
                    "__attribute__((visibility(\"default\"))) @property (readonly) int third;\n;\n"
                    "static __inline__ int page_twice(int n) { return n * 2; }\n"
                    "typedef unknown_t Lost;\n- (BOOL)fourth;\n") + "extern int after(void);\n"))
            self.assertEqual([unit.consts[name].value for name in ("PageKindOld", "PageKindNew", "PageMost")],
                             ["3", "4", "12"])
            self.assertLessEqual({"PageName"}, unit.consts.keys())
            self.assertLessEqual({"PageKind", "PageCheck"}, unit.types.keys())
            self.assertEqual([each.name for each in unit.tags["PageSize"].fields], ["wide", "high"])
            self.assertLessEqual({"page_count", "page_twice", "after"}, {*unit.functions})
            for name in ("first", "second", "third", "fourth"):
                self.assertFalse(unit.functions[f"Page.{name}"].is_static, name)


class AgainstClang(unittest.TestCase):
    """Each name that clang's own tree has for a large header is one that a binding can name."""

    def has_all(self, header: str, target: str, sdk: native_sdks.Sdk | None = None) -> None:
        with tempfile.TemporaryDirectory(prefix="btrc-clang-") as folder:
            environment = {} if sdk is None else {
                "SDKROOT": str(sdk.root), "BTRC_CC": native_sdks._script(Path(folder) / "cc", sdk.compiler)}
            with unittest.mock.patch.dict(os.environ, environment):
                language, store = loader.load(ROOT / "spec"), os.environ.get("BTRC_TOOL_STORE") or folder
                job = {"module": "App.Raw", "conventions": "apple", "target": target, "processor": "", "flags": [],
                       "native": sdk is None, "language": str(ROOT / "spec"), "identity": "", "store": store, "extras": {},
                       "cc": [environment.get("BTRC_CC", "cc")], "files": [(header, True, "")], "symbols": [], "overrides": {},
                       "quote_dirs": [], "search_dirs": [], "other": ""}
                unit = read(*bind_gen.read_c(job, bind_gen.convention_of(job, language), conventions.load_surface(language), ({}, {})))
                missing = {f"{kind} {name}" for kind, names in declared(job["cc"], header).items() for name in names
                           if not (any(name in getattr(unit, table) for table in KINDS[kind]) or name.startswith(NO_VALUE))}
        self.assertEqual(sorted(missing), [])
        self.assertGreater(len(unit.consts), 5_000)

    @live_macos
    def test_foundation_appkit_and_metal(self):
        for header in ("Foundation/Foundation.h", "AppKit/AppKit.h", "Metal/Metal.h"):
            with self.subTest(header):
                self.has_all(header, "macos")

    @live_macos
    def test_uikit(self):
        sdk = native_sdks.apple(self, "iphoneos")  # the dev shell names a version of macOS, which clang would take
        self.has_all("UIKit/UIKit.h", "ios", sdk._replace(compiler=[*sdk.compiler, "-target", "arm64-apple-ios"]))


if __name__ == "__main__":
    unittest.main()
