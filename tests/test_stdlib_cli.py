"""End-to-end tests for `Library.System.CLI` subcommands and typed option parsers.

From the repository root:
    nix develop -c env PYTHONPATH=engine/python:tests python3 -B -m unittest tests/test_stdlib_cli.py
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


def _run_cli(code: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "CliTest"
        pkg.mkdir()
        (pkg / "btrc.toml").write_text(manifest("CliTest", "Library.Core", "Library.System"))
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
        return proc.stdout.splitlines()


class TestStdlibCLI(unittest.TestCase):
    def test_typed_options_and_subcommands(self):
        lines = _run_cli("""import Library.System.CLI;

bool failsU64(CommandDef def, string raw) {
	try {
		CLIParser.parse(def, ["--handle", raw]).optionU64("handle");
		return false;
	} catch (CLIError e) {
		return true;
	}
}

bool failsF64(CommandDef def, string raw) {
	try {
		CLIParser.parse(def, ["--scale", raw]).optionF64("scale");
		return false;
	} catch (CLIError e) {
		return true;
	}
}

bool failsBool(CommandDef def, string raw) {
	try {
		CLIParser.parse(def, ["--strict", raw]).optionBool("strict");
		return false;
	} catch (CLIError e) {
		return true;
	}
}

bool rejectsSubName(CommandDef parent, string name) {
	try {
		parent.addSubcommand(CommandDef(name));
		return false;
	} catch (InvalidArgumentError e) {
		return true;
	}
}

void main() {
	// 1. Typed option parsers: optionU64, optionF64, optionBool, hasOption
	CommandDef typed = CommandDef("typed", "Typed options test")
		.addOption("port", "p", "NUM", "Port", "8080", false)
		.addOption("handle", "", "U64", "Handle", null, false)
		.addOption("scale", "", "F64", "Scale", null, false)
		.addOption("strict", "", "BOOL", "Strict", null, false);

	ParsedArgs p = CLIParser.parse(typed, ["--handle", "18446744073709551615", "--scale", "-2.5", "--strict", "  YeS "]);
	u64? h = p.optionU64("handle");
	f64? s = p.optionF64("scale");
	bool? b = p.optionBool("strict");
	Console.print(p.hasOption("port") && p.hasOption("handle") && !p.hasOption("absent"));
	Console.print(h == U64_MAX && s != null && Math.absFloat(s + 2.5) < 1e-12 && b == true);
	Console.print(p.optionU64("absent") == null && p.optionF64("absent") == null && p.optionBool("absent") == null);

	bool u64Zero = CLIParser.parse(typed, ["--handle=0"]).optionU64("handle") == u64(0);
	bool badU64 = failsU64(typed, "-1") && failsU64(typed, "abc") && failsU64(typed, "18446744073709551616") && failsU64(typed, "");
	bool badF64 = failsF64(typed, "NaN") && failsF64(typed, "inf") && failsF64(typed, "-inf") && failsF64(typed, "1e500") && failsF64(typed, "xyz");
	bool badBool = failsBool(typed, "maybe") && failsBool(typed, "2") && failsBool(typed, "") && failsBool(typed, "   ");
	bool boolTrue = CLIParser.parse(typed, ["--strict=true"]).optionBool("strict") == true
		&& CLIParser.parse(typed, ["--strict=1"]).optionBool("strict") == true
		&& CLIParser.parse(typed, ["--strict=on"]).optionBool("strict") == true;
	bool boolFalse = CLIParser.parse(typed, ["--strict=false"]).optionBool("strict") == false
		&& CLIParser.parse(typed, ["--strict=0"]).optionBool("strict") == false
		&& CLIParser.parse(typed, ["--strict=No"]).optionBool("strict") == false
		&& CLIParser.parse(typed, ["--strict= OFF "]).optionBool("strict") == false;
	Console.print(u64Zero && badU64 && badF64 && badBool && boolTrue && boolFalse);

	// 2. Subcommand registration validation, metadata, and defensive copy
	CommandDef addDef = CommandDef("add", "Add remote")
		.addFlag("track", "t", "Track branch")
		.addArg("name", "Remote name")
		.addArg("url", "Remote URL");
	CommandDef remoteDef = CommandDef("remote", "Manage remotes")
		.addFlag("dry-run", "", "Preview only")
		.addSubcommand(addDef);
	CommandDef diffDef = CommandDef("diff", "Compare files")
		.addOption("tolerance", "", "N", "Diff tolerance", "0", false)
		.addArg("a", "First file")
		.addArg("b", "Second file");
	CommandDef root = CommandDef("drive", "Driver CLI", "2.0")
		.addFlag("verbose", "v", "Verbose")
		.addOption("sock", "s", "PATH", "Socket path")
		.addSubcommand(remoteDef)
		.addSubcommand(diffDef);

	bool rejectsBadNames = rejectsSubName(root, "diff")
		&& rejectsSubName(root, "")
		&& rejectsSubName(root, "   ")
		&& rejectsSubName(root, " diff")
		&& rejectsSubName(root, "diff ")
		&& rejectsSubName(root, "-h")
		&& rejectsSubName(root, "--foo")
		&& rejectsSubName(root, "-");
	Vector<CommandDef> subsCopy = root.subcommands;
	subsCopy.clear();
	Console.print(rejectsBadNames && root.hasSubcommands && !addDef.hasSubcommands && root.subcommands.length == 2 && root.findSubcommand("remote") != null && root.findSubcommand("nope") == null);

	// 3. Nested subcommand dispatch with parent global options/flags + subcommand options
	ParsedArgs nested = CLIParser.parse(root, ["-v", "--sock", "/tmp/d.sock", "remote", "--dry-run", "add", "-t", "origin", "https://ex"]);
	ParsedArgs? remP = nested.subcommandArgs;
	ParsedArgs? addP = remP != null ? remP.subcommandArgs : null;
	bool nestedOk = nested.hasFlag("verbose")
		&& nested.option("sock") == "/tmp/d.sock"
		&& nested.subcommandName == "remote"
		&& !nested.helpRequested
		&& remP != null && remP.hasFlag("dry-run") && remP.subcommandName == "add"
		&& addP != null && addP.hasFlag("track") && addP.positional(0) == "origin" && addP.positional(1) == "https://ex"
		&& addP.subcommandName == null && addP.subcommandArgs == null;
	Console.print(nestedOk);

	// 4. Subcommand --help, formatHelpFor, root Commands: section, and unknown subcommand under --help
	ParsedArgs subHelp = CLIParser.parse(root, ["diff", "--help"]);
	ParsedArgs? diffHelpP = subHelp.subcommandArgs;
	string diffHelpTxt = CLIParser.formatHelpFor(root, subHelp);
	ParsedArgs nestedHelp = CLIParser.parse(root, ["remote", "add", "-h"]);
	string addHelpTxt = CLIParser.formatHelpFor(root, nestedHelp);
	string rootHelpTxt = CLIParser.formatHelp(root);

	ParsedArgs helpBogus = CLIParser.parse(root, ["--help", "bogus"]);
	ParsedArgs helpBogusThenValid = CLIParser.parse(root, ["--help", "bogus", "diff"]);
	ParsedArgs helpBogusThenFlag = CLIParser.parse(root, ["--help", "bogus", "--tolerance", "1"]);
	bool helpStopOk = helpBogus.helpRequested && helpBogus.subcommandName == null
		&& helpBogusThenValid.helpRequested && helpBogusThenValid.subcommandName == null && helpBogusThenValid.subcommandArgs == null
		&& CLIParser.formatHelpFor(root, helpBogusThenValid).contains("Commands:")
		&& helpBogusThenFlag.helpRequested && helpBogusThenFlag.subcommandName == null && helpBogusThenFlag.subcommandArgs == null;

	Console.print(subHelp.helpRequested && diffHelpP != null && diffHelpP.helpRequested && diffHelpTxt.contains("Usage: drive diff") && diffHelpTxt.contains("--tolerance"));
	Console.print(nestedHelp.helpRequested && addHelpTxt.contains("Usage: drive remote add") && rootHelpTxt.contains("Commands:") && rootHelpTxt.contains("remote  Manage remotes") && helpStopOk);

	// 5. Missing subcommand, unknown subcommand, and hybrid optional-arg root
	bool missSub = false;
	try {
		CLIParser.parse(root, ["-v"]);
	} catch (CLIError e) {
		missSub = e.message().contains("missing subcommand");
	}
	bool unkSub = false;
	try {
		CLIParser.parse(root, ["bogus"]);
	} catch (CLIError e) {
		unkSub = e.message().contains("unknown subcommand 'bogus'");
	}
	CommandDef hybrid = CommandDef("hybrid")
		.addArg("file", "Optional file", false, false)
		.addSubcommand(CommandDef("status", "Show status"));
	ParsedArgs hybEmpty = CLIParser.parse(hybrid, []);
	ParsedArgs hybFile = CLIParser.parse(hybrid, ["readme.md"]);
	ParsedArgs hybSub = CLIParser.parse(hybrid, ["status"]);
	Console.print(missSub && unkSub && hybEmpty.subcommandName == null && hybFile.positional(0) == "readme.md" && hybSub.subcommandName == "status");
}
""")
        self.assertEqual(lines, ["true"] * 9)

    def test_negative_numeric_positionals(self):
        lines = _run_cli("""import Library.System.CLI;

bool failsCli(CommandDef def, Vector<string> args, string expectedSubstr) {
	try {
		CLIParser.parse(def, args);
		return false;
	} catch (CLIError e) {
		return e.message().contains(expectedSubstr);
	}
}

void main() {
	CommandDef scroll = CommandDef("scroll", "Scroll viewport")
		.addFlag("verbose", "v", "Verbose")
		.addOption("dx", "", "NUM", "Horizontal delta", "0", false)
		.addArg("deltaY", "Vertical delta", true);
	CommandDef root = CommandDef("drive", "Driver").addSubcommand(scroll);

	// 1. Negative integers, decimals, and leading-dot decimals parse as positionals
	ParsedArgs r1 = CLIParser.parse(root, ["scroll", "-120"]);
	ParsedArgs? s1 = r1.subcommandArgs;
	ParsedArgs r2 = CLIParser.parse(root, ["scroll", "--dx", "-15.5", "-0.5"]);
	ParsedArgs? s2 = r2.subcommandArgs;
	ParsedArgs r3 = CLIParser.parse(root, ["scroll", "-.5", "-v"]);
	ParsedArgs? s3 = r3.subcommandArgs;
	Console.print(s1 != null && s1.positional(0) == "-120"
		&& s2 != null && s2.option("dx") == "-15.5" && s2.positional(0) == "-0.5"
		&& s3 != null && s3.positional(0) == "-.5" && s3.hasFlag("verbose"));

	// 2. Registered numeric short flags/options still win over negative-number positional fallback
	CommandDef withDigitFlag = CommandDef("ls")
		.addFlag("one", "1", "One entry per line")
		.addArg("target", "Optional target", false);
	ParsedArgs pFlag = CLIParser.parse(withDigitFlag, ["-1"]);
	CommandDef withDigitOpt = CommandDef("lvl")
		.addOption("level", "2", "N", "Compression level")
		.addArg("file", "Optional file", false);
	ParsedArgs pOpt = CLIParser.parse(withDigitOpt, ["-2", "high"]);
	Console.print(pFlag.hasFlag("one") && pFlag.positional(0) == null && pOpt.option("level") == "high");

	// 3. Non-numeric short flags, malformed numeric flags (-1x, -2foo, -inf, -nan, -1e500), bare "-.", and "--120" reject strictly
	bool rejectOk = failsCli(scroll, ["-."], "unknown flag '-.'")
		&& failsCli(scroll, ["-x"], "unknown flag '-x'")
		&& failsCli(scroll, ["--120"], "unknown flag '--120'")
		&& failsCli(scroll, ["-1x"], "unknown flag '-1'")
		&& failsCli(scroll, ["-2foo"], "unknown flag '-2'")
		&& failsCli(scroll, ["-inf"], "unknown flag '-i'")
		&& failsCli(scroll, ["-nan"], "unknown flag '-n'")
		&& failsCli(scroll, ["-1e500"], "unknown flag '-1'");
	Console.print(rejectOk);
}
""")
        self.assertEqual(lines, ["true"] * 3)


if __name__ == "__main__":
    unittest.main()
