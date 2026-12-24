"""Text in `Library.Core`: what `string` and the `Text` and `Data` modules do with text that is unusual or wrong.

From the repository root:
    nix develop -c env PYTHONPATH=tests:engine/python python3 -B -m unittest tests.test_core_text
"""

import gzip
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402


class Text(unittest.TestCase):
    def run_program(self, name: str, code: str, files: dict[str, str] | None = None) -> list[str]:
        """The lines that a package of one module prints, run in its own folder."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.package = Path(folder.name) / name
        self.package.mkdir()
        manifest = {"package.btrd": f"package {name};\ndependency Library.Core;\n", "Main.btrc": code}
        for file, text in (manifest | (files or {})).items():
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
		} catch (NulError error) {
			Console.print(error.message());
		}
		try {
			Console.print(UTF8.encodeUTF16UnitsNullTerminated(text).length);
		} catch (NulError error) {
			Console.print(error.message());
		}
	}
}
"""), ["4", "1", "4", *(line for at in (1, 0, 3) for line in [f"C would end this text at the NUL in byte {at}"] * 2)])

    def test_a_file_is_not_deleted_by_a_name_with_a_nul(self):
        lines = self.run_program("NulUnlink", """
import NulUnlink.Raw;

void main() {
	try {
		unlink("a\\0b");
		Console.print("deleted");
	} catch (NulError error) {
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
		} catch (NulError error) {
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
import Library.Core.Bytes.Bytes;
import Library.Core.Compression.{{CompressionError, Gzip}};

void show(string name, string hex, i64? most) {{
	try {{
		Console.print(f"{{name}}: {{string.fromBytes(Gzip.decompress(Bytes.hexDecode(hex), most))}}");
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


if __name__ == "__main__":
    unittest.main()
