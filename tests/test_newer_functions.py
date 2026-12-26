"""What a header says is newer than the oldest system that a program runs on.

    python3 -m unittest tests.test_newer_functions
"""

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

import header_text  # noqa: E402
import shared_tools  # noqa: E402, F401
from native_macos import live_macos  # noqa: E402
from test_xplat_binder_more import _build_intent_class  # noqa: E402

from btrc import build  # noqa: E402

SINCE = ("__attribute__((availability(macos,introduced={}))) __attribute__((availability(ios,introduced={}))) "
         "__attribute__((__availability__(android,strict,introduced=97)))")
HEADER = f"""
int late(int x) {SINCE.format("99.1", "98.2")};
extern const int lateNumber {SINCE.format("99.1", "98.2")}, earlyNumber;
static const int writtenNumber {SINCE.format("99.1", "98.2")} = 7;
#ifdef __OBJC__
{{root}}
@interface NSProcessInfo (Newer)
- (int)always {SINCE.format("10.15", "13.0")};
- (int)exact {SINCE.format("14.0", "17")};
- (int)later {SINCE.format("99.1", "98.2")};
@end
#endif
"""
OWN_ROOT = "@interface NSObject\n@end\n@interface NSProcessInfo : NSObject\n+ (NSProcessInfo *)processInfo;\n@end"
MANIFEST = """[package]
name = "Newer"
stdlib = ["Library.Core"]

[[native.bindings]]
module = "Newer.Raw"
os = ["macos", "ios", "ipados", "android"]
conventions = "{conventions}"
header = ["native/newer.h"]
symbols = [{symbols}]
{more}"""
PROGRAM = """import Newer.Raw;

void main() {
	NSProcessInfo? info = NSProcessInfo_processInfo();
	if (info != null) {
		try {
			Console.print(NSProcessInfo_later(info));
		} catch (PlatformError error) {
			Console.print(error.message());
		}
	}
}
"""
JAVA = """[package]
name = "Newer"
stdlib = ["Library.Core"]

[[native.bindings]]
module = "Newer.Intent"
conventions = "android"
sdk-jar = ["android.jar"]
symbols = [{symbols}]
{more}"""
VERSIONS = """<?xml version="1.0" encoding="utf-8"?>
<api version="3">
	<class name="android/content/Intent" since="1">
		<extends name="java/lang/Object"/>
		<implements name="android/os/Later" since="98"/>
		<method name="&lt;init>(Ljava/lang/String;)V"/>
		<method name="echoBytes([B)[B" since="97"/>
	</class>
	<class name="android/os/Later" since="5">
		<extends name="java/lang/Object"/>
		<method name="getAction()Ljava/lang/String;"/>
	</class>
</api>
"""


class NewerFunctions(unittest.TestCase):
    def package(self, symbols: list[str], more: str = "", root: str = OWN_ROOT, conventions: str = "apple") -> Path:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        package = Path(folder.name).resolve() / "Newer"
        (package / "native").mkdir(parents=True)
        (package / "native" / "newer.h").write_text(HEADER.replace("{root}", root))
        (package / "btrc.toml").write_text(MANIFEST.format(symbols=", ".join(f'"{each}"' for each in symbols), more=more,
                                                           conventions=conventions))
        (package / "Program.btrc").write_text(PROGRAM)
        return package

    def said(self, package: Path, target: str) -> list[str]:
        made = build.build(package, package.parent / "store", target=target, check_only=True)
        return [each for each in made.diagnostics if "E0144" in each]

    def test_the_error_names_the_function_and_the_version(self):
        symbols = [f"NSProcessInfo.{name}" for name in ("processInfo", "always", "exact")]
        for target, version, least in (("macos", "macOS 99.1", "14.0"), ("ios", "iOS 98.2", "17.0")):
            with self.subTest(target=target), mock.patch.dict(os.environ, {"BTRC_CC": " ".join(header_text.objc_compiler())}):
                self.assertEqual([], self.said(self.package(symbols), target))
                asks = self.package([*symbols, "NSProcessInfo.later"])
                [said] = self.said(asks, target)
                self.assertIn(f"'NSProcessInfo.later' needs {version}, and a program can run on a system from {least} on", said)
                remedy = said[said.index('"NSProcessInfo.later"'):]  # the line that the message gives repairs it
                (asks / "btrc.toml").write_text((asks / "btrc.toml").read_text() + f"\n[native.bindings.overrides]\n{remedy}\n")
                self.assertEqual([], self.said(asks, target))

    def test_the_rules_for_c_know_the_systems_too(self):
        for target, version, least in (("macos", "macOS 99.1", "14.0"), ("ipados", "iOS 98.2", "17.0"),
                                       ("android", "Android API level 97", "29")):
            with self.subTest(target=target):
                [said] = self.said(self.package(["late"], conventions="posix"), target)
                self.assertIn(f"'late' needs {version}, and a program can run on a system from {least} on", said)

    def test_a_variable_of_a_newer_system_is_refused_unless_the_header_has_its_value(self):
        self.assertEqual([], self.said(self.package(["earlyNumber", "writtenNumber"]), "macos"))
        [said] = self.said(self.package(["earlyNumber", "lateNumber"]), "macos")
        self.assertIn("'lateNumber' needs macOS 99.1, and a program can run on a system from 14.0 on", said)

    def test_a_function_of_c_has_to_be_looked_for_in_its_library(self):
        override = '\n[native.bindings.overrides.late]\nnewer = true\n'
        [said] = self.said(self.package(["late"], override), "macos")
        self.assertIn("'late' needs macOS 99.1, so its library has to be one with `load`", said)
        loads = '\n[[native.libraries]]\nmodules = ["Newer.Raw"]\nload = ["liblate.dylib"]\n'
        package = self.package(["late"], override + loads)
        self.assertEqual([], self.said(package, "macos"))
        [made] = package.glob("build/bindings/macos/Newer.Raw.btrc")
        self.assertIn("this computer's system is too old for it, it needs macOS 99.1", made.read_text())

    def test_java_has_the_versions_in_a_file_of_the_sdk(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        package, sdk = Path(folder.name).resolve() / "Newer", Path(folder.name).resolve() / "sdk"
        for each in (package, sdk / "data"):
            each.mkdir(parents=True)
        with zipfile.ZipFile(sdk / "android.jar", "w") as jar:
            jar.writestr("android/content/Intent.class", _build_intent_class())
        (package / "Program.btrc").write_text("import Newer.Intent;\n\nvoid main() {}\n")

        def said(*names: str, more: str = "") -> list[str]:
            (package / "btrc.toml").write_text(JAVA.format(symbols=", ".join(f'"Intent.{each}"' for each in names), more=more))
            return self.said(package, "android")

        with mock.patch.dict(os.environ, {"SDKROOT": str(sdk)}):
            [error] = said("new", "ints")
            self.assertIn("there's no data/api-versions.xml beside 'android.jar', and it says what an older system hasn't", error)
            (sdk / "data" / "api-versions.xml").write_text(VERSIONS)
            self.assertEqual([], said("new", "ints"))
            for name, version in (("echoBytes", 97), ("getAction", 98)):
                with self.subTest(name):
                    [error] = said("new", name)
                    self.assertIn(f"'Intent.{name}' needs Android API level {version}, and a program can run on a system from 29 on",
                                  error)
            self.assertEqual([], said("new", "echoBytes", more='\n[native.bindings.overrides."Intent.echoBytes"]\nnewer = true\n'))

    @live_macos
    def test_a_method_that_this_system_lacks_throws(self):
        package = self.package(["NSProcessInfo.processInfo", "NSProcessInfo.later"],
                               '\n[native.bindings.overrides."NSProcessInfo.later"]\nnewer = true\n'
                               '\n[[native.libraries]]\nmodules = ["Newer.Raw"]\nframework = "Foundation"\n',
                               "#import <Foundation/NSProcessInfo.h>")
        made = build.build(package, package.parent / "store")
        self.assertEqual([], made.diagnostics)
        ran = subprocess.run([made.executable], capture_output=True, text=True, timeout=30)
        self.assertIn("this computer's system is too old for it, it needs macOS 99.1", ran.stdout)


if __name__ == "__main__":
    unittest.main()
