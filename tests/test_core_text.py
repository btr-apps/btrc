"""Text in `Library.Core`: what `string` and the `Text` and `Data` modules do with text that is unusual or wrong.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_text
"""

import base64
import gzip
import io
import os
import random
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402


class Text(unittest.TestCase):
    def run_program(self, name: str, code: str, files: dict[str, str] | None = None) -> list[str]:
        """The lines that a package of one module prints, run in its own folder."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name) / name
        self.package.mkdir()
        files = {"Main.btrc": code, **(files or {})}
        if "[package]" not in (said := files.get("btrc.toml", "")):
            files["btrc.toml"] = f"{said}\n{manifest(name, 'Library.Core')}"
        for file, text in files.items():
            (self.package / file).write_text(text)
        result = build(self.package, Path(folder.name) / "store", jobs=2)
        self.assertEqual(result.diagnostics, [])
        self.executable = result.executable
        return self.run_again([])

    def run_again(self, args: list[str]) -> list[str]:
        done = subprocess.run([self.executable, *args], check=True, capture_output=True, text=True, cwd=self.package)
        return done.stdout.splitlines()


class TextForC(Text):
    """C ends text at its first NUL, so text with one inside would reach C cut short."""

    def test_text_with_a_nul_is_refused_where_c_would_cut_it(self):
        self.assertEqual(self.run_program("NulText", """
import Library.Core.Text.UTF8;

void main() {
	Console.print("abc".toNullTerminatedBytes().length);
	Console.print("".toNullTerminatedBytes().length);
	Console.print(UTF8.encodeUTF16UnitsNullTerminated("abc").length);
	for text in ["a\\0b", "\\0", "né\\0"] {
		try {
			Console.print(text.toNullTerminatedBytes().length);
		} catch (NULError error) {
			Console.print(error.message());
		}
		try {
			Console.print(UTF8.encodeUTF16UnitsNullTerminated(text).length);
		} catch (NULError error) {
			Console.print(error.message());
		}
	}
}
"""), ["4", "1", "4", *(line for at in (1, 0, 3) for line in [f"C would end this text at the NUL in byte {at}"] * 2)])

    def test_text_goes_whole_to_an_interface_that_takes_its_length(self):
        self.assertEqual(self.run_program("CountedText", """
import Library.Core.Text.UTF8;

void main() {
	for text in ["", "a\\0b", "é".slice(0, 1) + "b", "日🎧"] {
		string units = "";
		for unit in UTF8.encodeUTF16Units(text) { units += f" {i64(unit)}"; }
		Console.print(f"{UTF8.encodeUTF16Units(text).length}:{units}");
	}
}
"""), ["0:", "3: 97 0 98", "2: 65533 98", "3: 26085 55356 57255"])

    def test_a_file_is_not_deleted_by_a_name_with_a_nul(self):
        lines = self.run_program("NulUnlink", """
import NulUnlink.Raw;

void main() {
	try {
		unlink("a\\0b");
		Console.print("deleted");
	} catch (NULError error) {
		Console.print("refused");
	}
	unlink("c");
}
""", {"a": "kept", "c": "", "btrc.toml": '[[native.bindings]]\nmodule = "NulUnlink.Raw"\nconventions = "posix"\n'
                                         'sdk-header = ["unistd.h"]\nsymbols = ["unlink"]\n'})
        self.assertEqual((lines, (self.package / "a").exists(), (self.package / "c").exists()), (["refused"], True, False))

    def test_a_list_of_texts_with_a_nul_in_one_is_refused_and_released(self):
        lines = self.run_program("NulList", """
import NulList.Raw;

void main() {
	Console.print(count(["a", "b"]));
	// Each round allocates a list of 32 KB and a buffer for each text before it meets the NUL.
	Vector<string> texts = [];
	for (i64 index = 0; index < 4000; index += 1) {
		texts.push("");
	}
	texts.push("a\\0b");
	i64 refused = 0;
	i64 early = 0;
	for (i64 round = 0; round < 1500; round += 1) {
		try {
			count(texts);
		} catch (NULError error) {
			refused += 1;
		}
		if (round == 20) {
			early = peak();
		}
	}
	Console.print(refused);
	Console.print(peak() - early < 20000000);
}
""", {"t.h": "#include <stdint.h>\n#include <sys/resource.h>\n"
             "static inline int64_t count(const char *const texts[]) {\n"
             "\tint64_t n = 0;\n\twhile (texts[n]) { n++; }\n\treturn n;\n}\n"
             "static inline int64_t peak(void) {\n\tstruct rusage used;\n\tgetrusage(RUSAGE_SELF, &used);\n"
             "#ifdef __APPLE__\n\treturn used.ru_maxrss;\n#else\n\treturn used.ru_maxrss * 1024;\n#endif\n}\n",
      "btrc.toml": '[[native.bindings]]\nmodule = "NulList.Raw"\nconventions = "posix"\nheader = ["t.h"]\n'
                   'symbols = ["count", "peak"]\n'})
        self.assertEqual(lines, ["2", "1500", "true"])


class Compressed(Text):
    def test_every_member_of_a_joined_gzip_file_comes_out(self):
        first, second = gzip.compress(b"first,"), gzip.compress(b"second")
        damaged = second[:-8] + bytes([second[-8] ^ 1]) + second[-7:]
        streams = {"one": first, "joined": first + second, "empty": gzip.compress(b"") + second + gzip.compress(b""),
                   "padded": first + b"\0" * 3 + second + b"\0" * 512, "junk": first + b"junk",
                   "damaged": first + damaged, "cut": first + second[:-1], "marker": first + second[:1]}
        calls = "".join(f'\tshow("{name}", "{data.hex()}", null);\n' for name, data in streams.items())
        calls += "".join(f'\tshow("at most {most}", "{(first + second).hex()}", {most});\n' for most in (12, 11, 6, 5))
        lines = self.run_program("Joined", f"""
import Library.Core.Bytes.Hex;
import Library.Core.Compression.{{CompressionError, Gzip}};

void show(string name, string hex, i64? most) {{
	try {{
		Console.print(f"{{name}}: {{string.fromBytes(Gzip.decompress(Hex.decode(hex), most))}}");
	}} catch (CompressionError error) {{
		Console.print(f"{{name}}: error, {{error.message()}}");
	}}
}}

void main() {{
{calls}}}
""")
        large = "error, Deflate output exceeds maximum allowed size"
        self.assertEqual(lines, [
            "one: first,", "joined: first,second", "empty: second", "padded: first,second",
            f"junk: error, byte {len(first)} after the last Gzip member is no padding",
            "damaged: error, Gzip CRC-32 checksum mismatch", "cut: error, truncated Gzip CRC32/ISIZE trailer",
            "marker: error, truncated Gzip stream", "at most 12: first,second", *[f"at most {most}: {large}" for most in (11, 6, 5)]])


class ZipNames(Text):
    def test_other_programs_read_the_names(self):
        self.run_program("ZipNames", """
import Library.Core.Bytes.Hex;
import Library.Core.Compression.Zip;

i32 main(Vector<string> args) {
	ZipWriter writer = ZipWriter();
	for name in ["plain.txt", "é/中.txt", "😀", "half" + "é".slice(0, 1)] {
		writer.addText(name, name);
	}
	Console.print(Hex.encode(writer.finish()));
	if (args.length > 1) {
		for entry in ZipReader.open(Hex.decode(args[1])).entries() {
			Console.print(Hex.encode(entry.name.toBytes()));
		}
	}
	return 0;
}
""")
        # An archive as Info-ZIP writes it, with the bytes of the name as the system has them and no flag.
        plain = io.BytesIO()
        with zipfile.ZipFile(plain, "w") as archive:
            archive.writestr("aXb", "1")
        raw = plain.getvalue().replace(b"aXb", b"a\xffb")
        lines = self.run_again([raw.hex()])
        with zipfile.ZipFile(io.BytesIO(bytes.fromhex(lines[0]))) as archive:
            self.assertEqual(archive.namelist(), ["plain.txt", "é/中.txt", "😀", b"half\xc3".decode("cp437")])
            self.assertIsNone(archive.testzip())
        self.assertEqual(lines[1:], [b"a\xffb".hex()])

    def test_a_count_of_entries_that_the_directory_has_no_room_for(self):
        self.run_program("ZipCount", """
import Library.Core.Bytes.Hex;
import Library.Core.Compression.{CompressionError, Zip};

i32 main(Vector<string> args) {
	for (i64 i = 1; i < args.length; i += 1) {
		try {
			Console.print(ZipReader.open(Hex.decode(args[i])).entries().length);
		} catch (CompressionError error) {
			Console.print(error.message());
		}
	}
	return 0;
}
""")
        kept = io.BytesIO()
        with zipfile.ZipFile(kept, "w") as archive:
            archive.writestr("a", "")
        right = kept.getvalue()
        claims = [data[:-14] + struct.pack("<HH", count, count) + data[-10:]
                  for data, count in ((right, 1), (right, 2), (bytes.fromhex("504b0506") + bytes(18), 65534))]
        short = "the ZIP directory is too short for its entries"
        self.assertEqual(self.run_again([claim.hex() for claim in claims]), ["1", short, short])


class RegularExpressions(Text):
    maxDiff = None

    def spans(self, name: str, cases: list[tuple[str, str]], groups: bool = False) -> list[str]:
        """Every match of each pattern in its text as `start-end`, with those of its groups, or `!` for an error."""
        with_groups = """
				for (i64 number = 1; number <= match.groupCount; number += 1) {
					line = f"{line},{shown(match.groupSpan(number))}";
				}""" if groups else ""
        shown = """
string shown((i64, i64)? span) {
	if (span == null) {
		return "none";
	}
	var (start, end) = span;
	return f"{start}-{end}";
}
""" if groups else ""
        self.run_program(name, """
import Library.Core.Text.Regex;
""" + shown + """
i32 main(Vector<string> args) {
	for (i64 at = 1; at + 1 < args.length; at += 2) {
		string line = "";
		try {
			for match in Regex.compile(args[at]).findAll(args[at + 1]) {
				line = f"{line} {match.start}-{match.end}";""" + with_groups + """
			}
		} catch (FormatError error) {
			line = "!";
		}
		Console.print(line.trim());
	}
	return 0;
}
""")
        return self.run_again([part for case in cases for part in case])

    def test_what_a_pattern_means_or_an_error(self):
        cases = {
            ("\\bcat\\b", "a cat, bcat cat"): "2-5 12-15", ("\\Bcat", "a cat, bcat"): "8-11", ("\\Aa", "aa"): "0-1",
            ("a\\z", "aa"): "1-2", ("\\w+", "a_1 é"): "0-3", ("\\s\\S", "a b"): "1-3", ("\\D", "1a"): "1-2",
            (".", "é😀"): "0-2 2-6", ("[^a]", "aé"): "1-3", ("é+", "ééa"): "0-4", ("[à-ü]+", "xéè"): "1-5",
            ("", "é"): "0-0 2-2", ("\\x41\\u00e9\\u{1F600}", "Aé😀"): "0-7", ("a|ab", "ab"): "0-2",
            ("(?:ab)+", "abab"): "0-4", ("a{2,}", "aaa a"): "0-3", ("a{,2}", "a{,2}"): "0-5", ("\\.\\*\\-", ".*-"): "0-3",
            ("[]a-]+", "-]a"): "0-3", ("[[:alpha:][:digit:]]+", "é1a"): "2-4", ("\\t\\v", "\t\v"): "0-2",
        }
        wrong = ["(a)\\1", "\\q", "\\p{L}", "a*?", "a+?", "a{2}?", "a**", "a{2}{3}", "a*+", "*a", "{2}", "a|*", "(?=a)", "(?<n>a)",
                 "(?i)a", "[z-a]", "[a-\\d]", "[[:nope:]]", "a{3,2}", "a{257}", "\\x4", "\\u{D800}", "\\", "(", ")", "[a", "[\\b]"]
        found = self.spans("Meaning", [*cases, *((pattern, "a1") for pattern in wrong)])
        self.assertEqual(dict(zip([*cases, *wrong], found, strict=True)), cases | dict.fromkeys(wrong, "!"))

    def test_the_longest_first_match_and_its_groups_are_those_of_an_exact_search(self):
        source = random.Random(11)
        cases = [(self.pattern(source, 4), "".join(source.choice("abé 1-\n") for _ in range(source.randrange(9))))
                 for _ in range(800)]
        for (pattern, text), found in zip(cases, self.spans("Exact", cases, groups=True), strict=True):
            expected = self.exact(pattern, text)
            if re.search(r"\)[*+{]", pattern):  # Engines differ in which round of a repeated group counts if one is empty.
                found, expected = (re.sub(r",[^ ]*", "", spans) for spans in (found, expected))
            self.assertEqual(found, expected, f"{pattern!r} in {text!r}")

    def pattern(self, source: random.Random, depth: int) -> str:
        kind = source.random()
        if depth == 0 or kind < 0.35:
            return source.choice(["a", "b", "é", ".", "[ab]", "[^a]", "[a-cé]", "\\w", "\\W", "\\d", "\\s", "\\b", "\\B", "^", "$", "-"])
        if kind < 0.6:
            return "".join(self.pattern(source, depth - 1) for _ in range(source.randrange(1, 5)))
        opening = source.choice(["(", "(?:"])
        if kind < 0.8:
            return opening + "|".join(self.pattern(source, depth - 1) for _ in range(source.randrange(1, 4))) + ")"
        repeat = source.choice(["*", "+", "?", "{2}", "{0,2}", "{1,3}", "{2,}", "{0}"])
        return f"{opening}{self.pattern(source, depth - 1)}){repeat}"

    def exact(self, pattern: str, text: str) -> str:
        """What `spans` should give: Python tries every end for every start, the longest first."""
        python = pattern.replace("$", "\\Z").replace("\\B", "(?!\\b)")  # Python's `\\B` isn't the opposite of `\\b` in "".
        left = [re.compile(f"(?:{python})(?=(?s:.{{{count}}})\\Z)", re.ASCII) for count in range(len(text) + 1)]
        lines, at = [], 0
        while match := next((found for start in range(at, len(text) + 1) for rest in left[:len(text) - start + 1]
                             if (found := rest.match(text, start))), None):
            spans = [[len(text[:end].encode()) for end in span] if span[0] >= 0 else None for span in match.regs]
            lines.append(",".join(f"{span[0]}-{span[1]}" if span else "none" for span in spans))
            at = match.end() + (match.end() == match.start())
        return " ".join(lines)

    def test_a_pattern_of_open_classes_takes_as_long_as_it_is(self):
        self.run_program("OpenClasses", """
import Library.Core.Text.Regex;
i32 main(Vector<string> args) {
	if (args.length < 2) { return 0; }
	string open = "[" + "[:".repeat(1000000);
	for pattern in [open, open + "a]"] {
		try {
			Console.print(Regex.compile(pattern).find("x[")!.start);
		} catch (FormatError error) {
			Console.print(error.message().startsWith("this '[' is never closed"));
		}
	}
	return 0;
}
""")
        done = subprocess.run([self.executable, "all"], capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout.splitlines(), done.returncode), (["true", "1"], 0))

    def test_a_glob_of_open_classes_takes_as_long_as_it_is(self):
        self.run_program("OpenGlob", """
import Library.Core.Text.Glob;
i32 main(Vector<string> args) {
	if (args.length < 2) { return 0; }
	string open = "[".repeat(1000000);
	Console.print(f"{Glob.match(open, "[")} {Glob.match(open + "]", "[")} {Glob.match("[a[b?", "[a[bc")}");
	return 0;
}
""")
        done = subprocess.run([self.executable, "all"], capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout.splitlines(), done.returncode), (["false true true"], 0))

    def test_groups_and_replacements(self):
        self.assertEqual(self.run_program("Groups", """
import Library.Core.Text.Regex;

void main() {
	Regex pair = Regex.compile("(\\\\w+)=(\\\\d+)?");
	var match = pair.find("é: size=42, name=");
	if (match != null) {
		Console.print(f"{match.text} {match.group(0) || ""} {match.group(1) || ""} {match.group(2) || ""} {match.groupCount}");
		try {
			match.group(3);
		} catch (IndexError error) {
			Console.print(error.message());
		}
	}
	Console.print(pair.replaceEach("é: size=42, name=.", (found) => f"<{found.group(2) || "none"}>"));
	Console.print(pair.replaceAll("a=1 b=2", "\\\\1"));
	Console.print(Regex.compile("").replaceAll("né", "-"));
	Console.print(Regex.compile("\\\\bb").find("abb", 2) == null);
}
"""), ["size=42 size=42 size 42 2", "index 3 out of range for length 3", "é: <42>, <none>.", "\\1 \\1", "-n-é-", "true"])


class Data(Text):
    maxDiff = None

    def read(self, format_name: str, texts: list[str]) -> list[str]:
        """What `stringify` makes of each text once it is parsed, or the message of its error."""
        self.run_program(format_name + "Again", f"""
import Library.Core.Data.{format_name};

i32 main(Vector<string> args) {{
	for (i64 at = 1; at < args.length; at += 1) {{
		try {{
			Console.print({format_name}.stringify({format_name}.parse(args[at])).trim());
		}} catch (FormatError error) {{
			Console.print(error.message());
		}}
	}}
	return 0;
}}
""")
        return self.run_again(texts)

    def test_toml_dates_and_times(self):
        right = {
            "1979-05-27T07:32:00Z": "1979-05-27T07:32:00Z", "1979-05-27t00:32:00.5-07:00": "1979-05-27T00:32:00.5-07:00",
            "1979-05-27 07:32:00": "1979-05-27T07:32:00", "1979-05-27T07:32:00+00:00": "1979-05-27T07:32:00Z",
            "2000-02-29": "2000-02-29", "07:32:00": "07:32:00", "00:32:00.9999999999": "00:32:00.999999999", "[1979-05-27, 07:32:00]": "",
        }
        wrong = ["1979-02-29", "1979-13-01", "1979-5-27", "24:00:00", "07:32", "07:32:60", "07:32:00Z", "07:32:00.", "1979-05-27T07:32Z",
                 "1979-05-27T", "1979-05-27T07:32:00+24:00", "1979-05-27T07:32:00+0700", "1979-05-27x"]
        found = self.read("TOML", [f"a = {date}" for date in [*right, *wrong]])
        self.assertEqual(found, [f"a = {text or date}" for date, text in right.items()]
                         + [f"line 1, column 5 in a: '{date}' is no TOML date or time" for date in wrong])

    def test_a_mistake_in_toml_has_its_place(self):
        cases = {
            "[server]\nport = 80\nport = 81": "line 3, column 1 in server.port: duplicate TOML key 'port'",
            "[[s]]\na = 1\n[[s]]\nb = {c = [1, {d = 01}]}": "line 4, column 19 in s[1].b.c[1].d: leading zero in TOML number",
            "[a]\n[a]": "line 2, column 2 in a: duplicate TOML table header 'a'",
            "\"é é\".b = [1,\n  tru]": 'line 2, column 3 in ["é é"].b[1]: invalid digit in TOML number',
            "é = 1": "line 1, column 1: empty or invalid TOML bare key",
            "a = 1\rb = 2": "line 1, column 6 in a: a carriage return needs a line feed after it",
            "a = \"\"\"\r\"\"\"": "line 1, column 8 in a: a carriage return needs a line feed after it",
        }
        self.assertEqual(dict(zip(cases, self.read("TOML", list(cases)), strict=True)), cases)

    def test_a_mistake_in_json_has_its_place(self):
        cases = {
            '{"user": {"name": tru}}': "line 1, column 19 in user.name: expected JSON literal 'true'",
            '{"a": [1, {"b" 2}]}': "line 1, column 16 in a[1].b: expected ':' after JSON object key",
            '["é",\n [[], {}, 1, 01]]': "line 2, column 15 in [1][3]: leading zero in JSON number",
            '{"odd key": [1 2]}': "line 1, column 16 in [\"odd key\"]: expected ',' or ']' in JSON array",
            '{"a": {"b": 1}, "c": "open': "line 1, column 22 in c: unterminated JSON string",
            '{"a": {"b": 1},}': "line 1, column 16: expected string key in JSON object",
            "[1, 2": "line 1, column 6: unterminated JSON array", "": "line 1, column 1: unexpected end of JSON input",
            "[1e999]": "line 1, column 2 in [0]: this JSON number is too large",
        }
        self.assertEqual(dict(zip(cases, self.read("JSON", list(cases)), strict=True)), cases)


    def test_json_is_read_by_its_keys(self):
        text = """{"user": {"name": "Ada", "age": 36}, "none": null, "on": true, "big": 9223372036854775808,
"servers": [{"port": 80}, {"odd key": "yes", "port": 81.5}], "empty": []}"""
        cases = {
            'value["user"]["name"].text': "Ada", 'f"{value["user"]["age"].integer}"': "36", 'f"{value["user"]["age"].number}"': "36",
            'value["servers"].items[1]["odd key"].text': "yes", 'f"{value["on"].boolean} {value["on"].booleanOr(false)}"': "true true",
            # A missing value is an error only when it is read, and names the first key that isn't there.
            'value["user"]["mail"].text': "user.mail: this value is missing", 'value["users"]["first"]["mail"].text': "users: this value is missing",
            'value["users"]["first"]["mail"].textOr("nobody")': "nobody", 'f"{value["none"]["x"].integerOr(7)} {value["none"].integerOr(8)}"': "7 8",
            'f"{value["none"].exists} {value["none"].isNull} {value["nope"].exists} {value["nope"].isNull}"': "true true false false",
            # A value of another kind is always an error.
            'f"{value["user"]["name"].integerOr(1)}"': "user.name: expected a whole number, but it is text",
            'value["user"]["name"]["x"].textOr("nobody")': "user.name: expected an object, but it is text",
            'value["servers"].items[1]["port"].text': "servers[1].port: expected text, but it is a number with a fraction or outside i64",
            'f"{value["big"].integer}"': "big: expected a whole number, but it is a number with a fraction or outside i64",
            'value["servers"].items[2].path': "servers[2]: expected an item, but there are 2",
            'f"{value["servers"]["port"].exists}"': "servers: expected an object, but it is an array",
            'JSON.read("[1]")["a"].text': "expected an object, but it is an array", 'JSON.read("[1, 2]").items[1].path': "[1]",
            # Loops go forward one value at a time, and an index may also go back.
            "ports(value)": "servers[0].port=80 servers[1].port=81.5 servers[0].port", "keys(value)": "name:user.name age:user.age ",
            'JSON.stringify(value["servers"].items[1].value)': '{"odd key": "yes", "port": 81.5}', "JSON.stringify(value.value)": " ".join(
                text.replace("9223372036854775808", "9.223372036854776e+18").split()),
        }
        reads = "\n".join(f"\tlook(() => {code});" for code in cases)
        self.run_program("JSONRead", f"""
import Library.Core.Data.{{JSON, JSONNode}};

string ports(JSONNode value) {{
	JSONItems servers = value["servers"].items;
	string out = "";
	for server in servers {{
		out = out + f"{{server["port"].path}}={{server["port"].number}} ";
	}}
	return out + servers[0]["port"].path;
}}

string keys(JSONNode value) {{
	string out = "";
	for field in value["user"].fields {{
		out = out + f"{{field.key}}:{{field.value.path}} ";
	}}
	return out;
}}

void look(Function<string()> read) {{
	try {{
		Console.print(read());
	}} catch (FormatError error) {{
		Console.print(error.message());
	}}
}}

void all(JSONNode value) {{
{reads}
}}

i32 main(Vector<string> args) {{
	for (i64 at = 1; at < args.length; at += 1) {{
		all(JSON.read(args[at]));
		all(JSON.view(JSON.parse(args[at])));
	}}
	return 0;
}}
""")
        found = self.run_again([text])
        self.assertEqual(found[:len(cases)], list(cases.values()))
        self.assertEqual(found[len(cases):], list(cases.values()))


class DeflateCodes(Text):
    def block(self, literals: dict[int, int], distances: list[int], data: list[tuple[int, int]]) -> bytes:
        """A last block whose codes have the given lengths, followed by the bits of `data`."""
        lengths = [literals.get(symbol, 0) for symbol in range(257)] + distances
        # Each length from 0 to 15 has a code of 4 bits, which goes in with its first bit lowest.
        order = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15]
        fields = [(1, 1), (2, 2), (0, 5), (len(distances) - 1, 5), (15, 4)] + [(4 if symbol < 16 else 0, 3) for symbol in order]
        fields += [(int(f"{length:04b}"[::-1], 2), 4) for length in lengths] + data
        bits, count = 0, 0
        for value, width in fields:
            bits, count = bits | value << count, count + width
        return bits.to_bytes((count + 7) // 8 + 4, "little")

    def test_only_the_codes_that_zlib_takes(self):
        a, end = ord("a"), 256
        blocks = [
            self.block({a: 1, end: 1}, [0], [(0, 1), (1, 1)]), self.block({end: 1}, [0], [(0, 1)]), self.block({a: 1, end: 1}, [1], [(0, 1), (1, 1)]),
            self.block({a: 1, end: 1}, [1, 1], [(0, 1), (1, 1)]),
            # Some bits have no meaning, in the literals and in the distances.
            self.block({a: 2, end: 2}, [0], [(0, 2), (2, 2)]), self.block({end: 2}, [0], [(0, 2)]), self.block({a: 1, end: 1}, [2], [(0, 1), (1, 1)]),
            self.block({a: 1, end: 1}, [1, 2], [(0, 1), (1, 1)]),
            # There are too many codes, or none for the end.
            self.block({a: 1, ord("b"): 1, end: 1}, [0], [(0, 1), (1, 1)]), self.block({a: 1, ord("b"): 1}, [0], [(0, 1), (0, 32)]),
        ]
        self.run_program("DeflateCodes", """
import Library.Core.Bytes.Hex;
import Library.Core.Compression.{Deflate, CompressionError};

i32 main(Vector<string> args) {
	for (i64 at = 1; at < args.length; at += 1) {
		try {
			Console.print("=" + string.fromBytes(Deflate.decompress(Hex.decode(args[at]))));
		} catch (CompressionError error) {
			Console.print("error");
		}
	}
	return 0;
}
""")
        wants = []
        for block in blocks:
            try:
                wants.append("=" + zlib.decompressobj(-15).decompress(block).decode())
            except zlib.error:
                wants.append("error")
        self.assertEqual(wants, ["=a", "=", "=a", "=a", *["error"] * 6])
        self.assertEqual(self.run_again([block.hex() for block in blocks]), wants)


class BrotliStreams(Text):
    # Streams that brotli 1.2.0 wrote, with the length and the CRC-32 of what is in them.
    WRITTEN_ELSEWHERE = [
        # A word of the dictionary.
        (98, 0xfb21d3e6,
         "4QgDQCZ/7q+vpHd9+8gQMgAPuPiQUp0WusUU8JC1alMuBTzfHio1T7XSKpxSVTTPSqMi1AW2wuOLc/xn0tbX9z89ROuDwq5LBYU4AAiYj6VvPxATrEahqqoQ"),
        # One of the last four distances.
        (115, 0xafa0cb3e,
         "E3IAAICqqqrq/3RluBvY4XA2O9lBDwagp5OYGSiYgamp2OFKPAAHY0EkJokB7rRpUKliEN4IOk0cLnRSXukkJzmJBzJAMwNq59+kv54a5AaDDaa8c7vw0lSU/1AnlxeCj89lFhU="),
        # Contexts of UTF-8 text.
        (365, 0x3ec79b7f,
         "IZQBQGOkRmqa2zU0CEt0veFxvz6HQ7kuJRG1ucFpoFwW8IADRYNuA+42Bp7pEHE8oXGCTiU6yIG2183jgXY6H8tiSHQXPmpw9i+W3c3N5YIXUDcAFgEMfWeMH2EQgMZIjdQ0t4OJHGlA"
         "n1+EChxywHoP2iJKgmADDtwCDCKexAaHnNF3bQEFhW3IpGHiz6PZfZonyP6TowI="),
        # Contexts of numbers with a sign.
        (654, 0xf0287ae1,
         "olEAxDN53HtULefuqfdnn2faNlIhv7vocTAkl5SKAIh/yy7UnxTKA3h5KJ/bdnMPk8mlvFnBUvMgWEi3JA2cH/2UImxb/n8QS4KIpXYcE2ysQcKld6AJvNTQu8BT+Pz+TzdP+duvcMtC"
         "LxUlUx96MWaNpmjuRM01F8hKGm4+v2t7PWYttYbCv9K5EmyVKCpCVpYLb10mUowkRErIaDn50FjorTpqUH3yPfc5jPvZ3R38ed0BArS6hcyrD5rFS310rchajQ4L3O5tw4p5h9fl9uA7"
         "LgyzNDBOqDfxoQ8QigjBAmCoDNv/T0XjMW2eq9qwNWjwluhdDAIfeJWSjMrAAQ=="),
        # Block types.
        (2000, 0xc1b6ffdc,
         "G88HI5KGzRyIOhPsGMqUAsJngJ5XNsf503qzclrxJ2iwLxR/FBKhVhinGo103bI3cGpAvA0NVRUdPpvjK6p6D1bJH/Q5mFhc36JuCzk/Gw4PbdEwUMbxHFQI4HKPD/hg/Pdz0ti1aU6g"
         "BCOJKdYoAktBvYlvhZSjIzxskWaJ34dBxgpQ++O7jL8eqTwQX/UP2f82KFHI41jTpOCnGGhWbx6/AXfnde8SBC+kTr9BMpO1//SdtW8fMgw/mUH4AF5VH32leB8GIXEt/aF5w+BZ3kr3"
         "9tvvFxWSV22Fs7qoxPIw/vJQiEimN9J1UveeV8tVmFMixqlIOg3W19KvZ5Wmh9i+oqv1/+AWom2HlACVFq7KdBgeE43iqsJhNrDUH7M3GH/AT/4oOH4+8Tqufrupe9PNQpf36pff8d4L"
         "ZiHJ74YDXVPOCdwBekAfAAgMAoZAIsAIPM6szIBKABPYFP6ZsFs9lzsZPqXZ4dyVZm70UPcipmpf8BHSGe/20oNFyTjApRK8KN7AVd4JX3Uybwa+W0Z4VNbkNNTJYsqTYoddHdKX+EaP"
         "WioNwgJkNQuXHsBMOICYdkOe5kGHZoqPTvIuPURZ5QPAyznqV63ql2k+ZKONMNPYOJzM7hT4wT2VKXz21LyqsTgN1CZM+0koMZOgeMdhO+3pErwUVpi/sqjdRRxKESYd4Fce1SIut/Ik"
         "ljph70Bxhf2VurrvSRH+oaIxgykrnUlbBXWDrXSmGbuHomEmj7u8qdRmfDJwlEIWcTEXU+tcwT46bCI862RopRlSoI4gO9O5O9pv0nAsNk2ylO6ArxGaIw1S4SVNHU6iOH3Kn6knJpzU"
         "uMQvmAqNB1t50pe6jmCSlgOaysPiAlt4IwknLQhBtw8l+wYccrDRnBfJaGqlWU3NdtnB7gxrU2ADp5NsuuFGCt2uHFqEJsZcqjbFN+ZJIg0XOuQr5DpAL/Mbbq5dfH3vchWBzgiub66v"
         "XmZdl+gT8nLnQ195VWh4xSLm08uzPcqr5FOofpKo6qsUggA="),
    ]
    # For words of 4 to 24 bytes, how many bits the number of a word has.
    NUMBER_BITS = dict(zip(range(4, 25), [10, 10, 11, 11, 10, 10, 10, 10, 10, 9, 9, 8, 7, 7, 8, 7, 7, 6, 6, 5, 5], strict=True))
    # How much longer each of the 121 transforms makes a word.
    ADDED = [
        0, 1, 2, -1, 1, 5, 1, 3, 4, 0, 5, -2, -1, 3, 2, 2, 4, 4, 3, 1, 1, 2, 1, -3, 1, 5, -3, -2, 3, 6, 1, 2, 1, 3, -4, 6, 1, 6, 4, -5,
        -6, 5, -4, 6, 0, 4, 4, 4, -7, 3, 2, 1, 3, 3, -9, -7, -6, 1, 2, -8, 4, 3, 9, -5, -9, 3, 1, 2, 1, 2, 2, 2, 5, 13, 1, 7, 1, 2, 1, 1,
        5, 3, 3, 2, 3, 1, 2, 1, 2, 2, 4, 3, 4, 5, 1, 4, 2, 2, 3, 1, 4, 1, 2, 2, 2, 2, 4, 2, 2, 2, 3, 3, 1, 1, 2, 2, 2, 3, 3, 3, 3]

    def decompress(self, streams: list[bytes]) -> list[bytes | str]:
        self.run_program("BrotliStreams", """
import Library.Core.Bytes.Hex;
import Library.Core.Compression.{Brotli, CompressionError};

i32 main(Vector<string> args) {
	for (i64 at = 1; at < args.length; at += 1) {
		try {
			Console.print("=" + Hex.encode(Brotli.decompress(Hex.decode(args[at]))));
		} catch (CompressionError error) {
			Console.print(error.message());
		}
	}
	return 0;
}
""")
        return [bytes.fromhex(line[1:]) if line.startswith("=") else line for line in self.run_again([stream.hex() for stream in streams])]

    def words(self, words: list[tuple[int, int, int]]) -> bytes:
        """What comes out of streams that only name words of the dictionary, each with its size in the output, its own length and its number."""
        copies = [(2, 0), (3, 0), (4, 0), (5, 0), (6, 0), (7, 0), (8, 0), (9, 0), (10, 1), (12, 1), (14, 2), (18, 2), (22, 3)]
        distances = [(((2 + (code & 1)) << 1 + (code >> 1)) - 4, 1 + (code >> 1)) for code in range(48)]
        streams = []
        for start in range(0, len(words), 1000):
            fields, done = [(1, 1), (7, 3)], 0
            for size, length, number in words[start:start + 1000]:
                # No copy reaches further back than the start of the output, so a longer distance is a word.
                distance = done + number
                copy = max(index for index, (base, _) in enumerate(copies) if base <= length)
                code = max(index for index, (base, _) in enumerate(distances) if base <= distance)
                # The header of a meta-block, then codes of one symbol for the literals, the commands and the distances.
                fields += [(0, 3), (size - 1, 16), (0, 14), (1, 4), (0, 8), (1, 4), ((128 if copy < 8 else 192) + copy % 8, 10), (1, 4), (16 + code, 6)]
                fields += [(length - copies[copy][0], copies[copy][1]), (distance - distances[code][0], distances[code][1])]
                done += size
            bits, count = 0, 0
            for value, width in [*fields, (3, 2)]:
                bits, count = bits | value << count, count + width
            streams.append(bits.to_bytes((count + 7) // 8, "little"))
        found = self.decompress(streams)
        self.assertEqual([part for part in found if isinstance(part, str)], [])
        return b"".join(part for part in found if isinstance(part, bytes))

    def test_streams_of_another_encoder(self):
        found = self.decompress([base64.b64decode(text) for _, _, text in self.WRITTEN_ELSEWHERE])
        self.assertEqual([part if isinstance(part, str) else (len(part), zlib.crc32(part)) for part in found],
                         [(length, check) for length, check, _ in self.WRITTEN_ELSEWHERE])

    def test_every_word_of_the_dictionary(self):
        words = [(length, length, number) for length, bits in self.NUMBER_BITS.items() for number in range(1 << bits)]
        # The size and the CRC-32 that appendix A of RFC 7932 gives.
        found = self.words(words)
        self.assertEqual((len(found), zlib.crc32(found)), (122784, 0x5136cb04))

    def test_every_transform_of_a_word(self):
        words = [(length + added, length, number | transform << self.NUMBER_BITS[length]) for transform, added in enumerate(self.ADDED)
                 for length in range(10, 15) for number in range(transform % 32, 1 << self.NUMBER_BITS[length], 32)]
        # The CRC-32 of what brotli 1.2.0 makes of these streams.
        self.assertEqual(zlib.crc32(self.words(words)), 0x4d42e503)

    def test_damaged_streams(self):
        whole = base64.b64decode(self.WRITTEN_ELSEWHERE[0][2])
        found = self.decompress([whole + b"\0", whole[:-1], b"\x11", b""])
        self.assertEqual(found, ["data after the end of the Brotli stream", "unexpected end of bit stream", "invalid Brotli window size",
                                 "unexpected end of bit stream"])


class Searches(Text):
    def test_a_search_takes_as_long_as_the_texts(self):
        # Every place in the text has the start of the needle, and only its other end differs.
        self.run_program("LongSearch", """
i32 main(Vector<string> args) {
	if (args.length < 2) { return 0; }
	string text = "a".repeat(4000000);
	string pairs = "ab".repeat(2000000);
	// The needle's ends fit at every place, and a byte beside one of them doesn't, so each place takes a short look.
	for needle in ["ab" + "a".repeat(20), "a".repeat(20) + "ba", "a" + "b".repeat(20) + "a"] {
		Console.print(f"{text.indexOf(needle)} {text.lastIndexOf(needle)} {text.contains(needle)} {text.split(needle).length} {text.replace(needle, "") == text}");
	}
	for needle in ["a".repeat(2000000) + "b", "b" + "a".repeat(2000000), "ab".repeat(1000000) + "bb", "aa" + "ab".repeat(1000000)] {
		for where in [text, pairs] {
			bool isSame = where.replace(needle, "") == where;
			Console.print(f"{where.indexOf(needle)} {where.lastIndexOf(needle)} {where.contains(needle)} {where.split(needle).length} {isSame}");
		}
	}
	return 0;
}
""")
        done = subprocess.run([self.executable, "all"], capture_output=True, text=True, timeout=30)
        self.assertEqual((done.stdout.splitlines(), done.returncode), (["-1 -1 false 1 true"] * 11, 0))

    def test_a_search_finds_what_comparing_at_each_place_finds(self):
        # All short texts of two letters, and long ones that repeat a word with some letters changed.
        self.assertEqual(self.run_program("SameSearch", """
bool isAt(string text, string needle, i64 at) {
	for (i64 index = 0; index < needle.length; index += 1) {
		if (text.byteAt(at + index) != needle.byteAt(index)) { return false; }
	}
	return true;
}
i64 slowFirst(string text, string needle, i64 from) {
	for (i64 at = from; at + needle.length <= text.length; at += 1) {
		if (isAt(text, needle, at)) { return at; }
	}
	return -1;
}
i64 slowLast(string text, string needle) {
	for (i64 at = text.length - needle.length; at >= 0; at -= 1) {
		if (isAt(text, needle, at)) { return at; }
	}
	return -1;
}
string letters(i64 bits, i64 length) {
	StringBuilder made = StringBuilder();
	for (i64 index = 0; index < length; index += 1) { made.append(((bits >> index) & 1) == 0 ? "a" : "b"); }
	return made.toString();
}
string changed(string text, i64 at) {
	return text.slice(0, at) + (text.byteAt(at) == 0x61 ? "b" : "a") + text.slice(at + 1, text.length);
}
class Random {
	u64 state = 1;
	public i64 below(i64 count) {
		self.state = self.state * 6364136223846793005 + 1442695040888963407;
		return i64((self.state >> 33) % u64(count));
	}
	/// `word` again and again, with `changes` letters changed.
	public string repeated(string word, i64 length, i64 changes) {
		string text = word.repeat(length / word.length + 1).slice(0, length);
		for (i64 change = 0; change < changes; change += 1) {
			text = changed(text, self.below(length));
		}
		return text;
	}
}
void main() {
	i64 wrong = 0;
	i64 found = 0;
	for (i64 length = 0; length < 11; length += 1) {
		for (i64 bits = 0; bits < (1 << length); bits += 1) {
			string text = letters(bits, length);
			// The first sixteen places are looked at one by one, so the same text is also searched behind and before others.
			string before = "c".repeat(16 + bits % 9) + text;
			string after = text + "c".repeat(16 + bits % 9);
			for (i64 size = 1; size < 6; size += 1) {
				for (i64 other = 0; other < (1 << size); other += 1) {
					string needle = letters(other, size);
					i64 from = (bits + other) % 4;
					wrong += text.indexOf(needle, from) == slowFirst(text, needle, from) && text.lastIndexOf(needle) == slowLast(text, needle) ? 0 : 1;
					wrong += before.indexOf(needle) == slowFirst(before, needle, 0) && after.lastIndexOf(needle) == slowLast(after, needle) ? 0 : 1;
				}
			}
		}
	}
	Random random = Random();
	for (i64 round = 0; round < 6000; round += 1) {
		string word = letters(random.below(64), 1 + random.below(6));
		string text = random.repeated(word, 500 + random.below(700), random.below(4));
		i64 size = random.below(2) == 0 ? 1 + random.below(40) : 100 + random.below(350);
		string needle = random.repeated(word, size, random.below(3));
		if (random.below(3) == 0) {
			i64 start = random.below(text.length - size);
			needle = text.slice(start, start + size);
		}
		if (random.below(2) == 0) {
			// Two changes as far apart as the needle is long, so that it only just fits between them or doesn't.
			i64 at = random.below(text.length - size - 2);
			text = changed(changed(text, at), at + size + random.below(3));
		}
		i64 from = random.below(3) * random.below(200);
		i64 first = text.indexOf(needle, from);
		i64 last = text.lastIndexOf(needle);
		found += first >= 0 ? 1 : 0;
		wrong += first == slowFirst(text, needle, from) && last == slowLast(text, needle) ? 0 : 1;
	}
	Console.print(f"wrong {wrong}, found and not found {found > 1000 && found < 5500}");
}
"""), ["wrong 0, found and not found true"])


class Ranges(Text):
    def test_the_error_names_both_numbers(self):
        self.assertEqual(self.run_program("Ranges", """
import Library.Core.Collections.Array;

void show(Function<void()> call) {
	try {
		call();
		Console.print("fine");
	} catch (IndexError error) {
		Console.print(error.message());
	}
}
void main() {
	string text = "1000";
	show(() => { text.substring(1, 4); });
	show(() => { text.substring(4, 0); });
	show(() => { text.substring(-1, 2); });
	show(() => { text.substring(2, -1); });
	show(() => { text.substring(I64_MAX, I64_MAX); });
	MemoryRange<u16> numbers = MemoryRange.allocate<u16>(4);
	show(() => { numbers.subrange(1, 4); });
	show(() => { numbers.slice(I64_MAX, 1); });
	Array<i64> four = Array<i64>(4, 0);
	Array<i64> two = Array<i64>(2, 0);
	show(() => { four.copyRange(1, two, 0, 3); });
	show(() => { four.copyRange(3, two, 0, 2); });
	show(() => { four.copyRange(2, two, 0, 2); });
	Vector<i64> list = [1, 2, 3, 4];
	show(() => { list.slice(3, 1); });
	show(() => { four.slice(0, 5); });
	show(() => { text.slice(-1, 2); });
}
"""), ["start 1 with count 4 is out of range for length 4", "fine",
        "start -1 with count 2 is out of range for length 4", "start 2 with count -1 is out of range for length 4",
        "start 9223372036854775807 with count 9223372036854775807 is out of range for length 4",
        "start 1 with count 4 is out of range for length 4",
        "start 9223372036854775807 with count 1 is out of range for length 4",
        "start 0 with count 3 is out of range for length 2", "start 3 with count 2 is out of range for length 4", "fine",
        "start 3 with count -2 is out of range for length 4", "start 0 with count 5 is out of range for length 4",
        "start -1 with count 3 is out of range for length 4"])


    def test_the_error_of_a_copied_text_names_its_length(self):
        self.assertEqual(self.run_program("CopiedText", """
void main() {
	MemoryRange<u8> four = MemoryRange.allocate<u8>(4);
	for start in [2, -1, I64_MAX, 1] {
		try {
			"abc".copyIntoRange(four, start);
			Console.print(four[3]);
		} catch (IndexError error) {
			Console.print(error.message());
		}
	}
}
"""), ["start 2 with count 3 is out of range for length 4", "start -1 with count 3 is out of range for length 4",
        "start 9223372036854775807 with count 3 is out of range for length 4", "99"])


class Characters(Text):
    def test_split_by_nothing_gives_whole_characters(self):
        self.run_program("SplitByNothing", """
i32 main(Vector<string> args) {
	for (i64 at = 1; at < args.length; at += 1) {
		Console.print(string.join(args[at].split(""), "|"));
	}
	return 0;
}
""")
        texts = ["é", "aé中😀b", "e\u0301", "abc", ""]
        self.assertEqual(self.run_again(texts), ["|".join(text) for text in texts])


class BrokenText(Text):
    # Text with half a character: what is left of it is one broken part, however many bytes that has.
    HALVES = """
Vector<string> halves() {
	string three = "中";
	string four = "😀";
	return ["a" + three.slice(0, 2) + "b", "a" + four.slice(0, 3), four.slice(2, 4), three.slice(0, 1) + three.slice(0, 2) + "é"];
}
"""

    def test_a_broken_part_is_one_character_everywhere(self):
        lines = self.run_program("BrokenParts", self.HALVES + """
import Library.Core.Bytes.Hex;
import Library.Core.Data.JSON;
import Library.Core.Text.{Unicode, UTF8};

void main() {
	for text in halves() {
		string repaired = UTF8.decodeLossy(text.toBytes());
		bool texts = Unicode.toLower(text) == repaired && Unicode.toUpper(text) == Unicode.toUpper(repaired) && Unicode.normalizeNFC(text) == repaired;
		bool json = JSON.stringify(JSONValue.Text(text)) == JSON.stringify(JSONValue.Text(repaired));
		Console.print(f"{text.split("").length} {UTF8.codePointCount(text)} {Unicode.displayWidth(text)} {Unicode.graphemes(text).length} {texts} {json}");
	}
}
""")
        self.assertEqual(lines, [f"{count} {count} {count} {count} true true" for count in (3, 2, 2, 3)])

    def test_what_is_written_can_be_read_again(self):
        lines = self.run_program("BrokenWritten", self.HALVES + """
import Library.Core.Data.{JSON, TOML};
import Library.Core.Text.UTF8;

void main() {
	for text in halves() {
		string repaired = UTF8.decodeLossy(text.toBytes());
		Map<string, TOMLValue> toml = {text: TOMLValue.Text(text)};
		Map<string, JSONValue> json = {text: JSONValue.Text(text)};
		string? fromTOML = TOML.asString(TOML.parse(TOML.stringify(toml))[repaired] || TOMLValue.Bool(false));
		Console.print(f"{fromTOML == repaired} {JSON.read(JSON.stringify(JSONValue.Object(json)))[repaired].text == repaired}");
	}
}
""")
        self.assertEqual(lines, ["true true"] * 4)


class TextFromBytes(Text):
    def test_only_utf_8_becomes_a_string(self):
        self.run_program("StrictText", """
import Library.Core.Bytes.Hex;

void look(string hex) {
	try {
		string text = string.fromBytes(Hex.decode(hex));
		Console.print(Hex.encode(text.toBytes()));
	} catch (FormatError error) {
		Console.print(error.message());
	}
}

i32 main(Vector<string> args) {
	for (i64 at = 1; at < args.length; at += 1) {
		look(args[at]);
	}
	for (i64 byte = 126; byte < 130; byte += 1) {
		try {
			Console.print(string.fromByte(u8(byte)));
		} catch (FormatError error) {
			Console.print(error.message());
		}
	}
	Console.print(string.fromBytes(Hex.decode("61ff"), 1));
	return 0;
}
""")
        source = random.Random(5)
        pieces = [b"a", b"plain text, more than thirty-two bytes of it", "é".encode(), "中".encode(), "😀".encode(), b"\0"]
        broken = [b"\xff", b"\x80", b"\xc3", b"\xe4\xb8", b"\xf0\x9f\x98", b"\xc0\xaf", b"\xed\xa0\x80", b"\xf4\x90\x80\x80", b"\xe0\x80\x80"]
        cases = [b"".join(source.choice(pieces if source.random() < 0.95 else broken) for _ in range(source.randint(1, 12))) for _ in range(800)]
        wants = []
        for case in cases:
            try:
                wants.append(case.decode().encode().hex())
            except UnicodeDecodeError as error:
                wants.append(f"the bytes are no UTF-8 from byte {error.start} on")
        self.assertGreater(sum("no UTF-8" in want for want in wants), 100)
        found = self.run_again([case.hex() for case in cases])
        self.assertEqual(found, [*wants, "~", "\x7f", *["the bytes are no UTF-8 from byte 0 on"] * 2, "a"])

    def test_a_photo_with_a_latin_1_caption_opens(self):
        # One entry: the image description, 5 bytes of text at byte 26.
        caption = b"caf\xe9\0"
        photo = b"II*\0" + (8).to_bytes(4, "little") + b"\1\0" + struct.pack("<HHII", 0x010E, 2, len(caption), 26) + bytes(4) + caption
        lines = self.run_program("Caption", f"""
import Library.Core.Bytes.Hex;
import Library.Image.{{Exif, ExifTables}};

void main() {{
	Console.print(ExifReader.parse(Hex.decode("{photo.hex()}")).getString(ExifTag.ImageDescription) || "none");
}}
""", {"btrc.toml": manifest("Caption", "Library.Core", "Library.Image")})
        self.assertEqual(lines, ["caf\ufffd"])


class SystemText(Text):
    def test_a_name_keeps_the_bytes_that_the_system_gave(self):
        self.run_program("SystemNames", """
import Library.Core.Bytes.Hex;
import Library.System.{Directory, Env, File};

i32 main(Vector<string> args) {
	if (args.length < 2) {
		return 0;
	}
	Console.print(Hex.encode((Env.get("NAME_OF_BYTES") || "").toBytes()));
	for entry in Directory.list(args[1]) {
		string content = entry.isSymlink ? File.readLink(entry.path) : File.readText(entry.path);
		Console.print(f"{Hex.encode(entry.name.toBytes())} {Hex.encode(content.toBytes())}");
		File.remove(entry.path);
	}
	return 0;
}
""", {"btrc.toml": manifest("SystemNames", "Library.Core", "Library.System")})
        broken = b"a\xffb"
        folder = bytes(self.package) + b"/names"
        os.mkdir(folder)
        os.symlink(broken, folder + b"/link")
        names = {b"link": broken, "é".encode(): b"1"}
        if sys.platform != "darwin":  # Its file systems take UTF-8 only.
            names[broken] = b"2"
        for name, content in names.items():
            if name != b"link":
                Path(os.fsdecode(folder + b"/" + name)).write_bytes(content)
        done = subprocess.run([self.executable, os.fsdecode(folder)], check=True, capture_output=True, text=True, env=os.environ | {"NAME_OF_BYTES": os.fsdecode(broken)})
        self.assertEqual(done.stdout.splitlines(), [broken.hex(), *(f"{name.hex()} {names[name].hex()}" for name in sorted(names))])
        self.assertEqual(os.listdir(folder), [])

    def test_a_symbol_keeps_its_bytes(self):
        # A PE file with nothing but two symbols: one name in the record, one in the table of long names.
        names = [b"f\xe9", b"a_long_name_\xff"]
        header = 64 + 4 + 20
        records = names[0].ljust(8, b"\0") + struct.pack("<IhHBB", 16, 1, 0, 2, 0) + struct.pack("<IIIhHBB", 0, 4, 32, 1, 0, 2, 0)
        image = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664, 0, 0, header, 2, 0, 0)
        image += records + struct.pack("<I", 4 + len(names[1]) + 1) + names[1] + b"\0"
        lines = self.run_program("SymbolNames", f"""
import Library.Core.Bytes.Hex;
import Library.System.Symbols;

void main() {{
	for symbol in BinarySymbols.parse(Hex.decode("{image.hex()}")) {{
		Console.print(f"{{symbol.address}} {{Hex.encode(symbol.name.toBytes())}}");
	}}
}}
""", {"btrc.toml": manifest("SymbolNames", "Library.Core", "Library.System")})
        self.assertEqual(lines, [f"16 {names[0].hex()}", f"32 {names[1].hex()}"])

    def test_a_script_error_shows_the_whole_character(self):
        lines = self.run_program("ScriptCharacter", """
import Library.Scripting.Engine;

void main() {
	try {
		ScriptEngine().eval("1 + é");
	} catch (IError error) {
		Console.print(error.message());
	}
}
""", {"btrc.toml": manifest("ScriptCharacter", "Library.Core", "Library.Scripting")})
        self.assertEqual(len(lines), 1)
        self.assertIn("unexpected character 'é'", lines[0])


if __name__ == "__main__":
    unittest.main()
