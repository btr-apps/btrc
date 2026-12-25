"""A library like sqlite3 from its header and a few lines of `btrc.toml`: objects that end once, text in both directions,
rows that a callback takes, and errors with the library's own text. The last class does it with the Mac's sqlite3."""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import manifests
from native_macos import live_macos
from test_interop_safety import ROOT, Interop

from btrc import build

HEADER = r"""#include <stdio.h>
#include <stdlib.h>
#include <string.h>
typedef struct lib_db { int tables; } lib_db;
static inline int lib_open(const char *name, lib_db **db) {
    *db = malloc(sizeof **db);
    (*db)->tables = 1;
    return strcmp(name, "locked") ? 0 : 14;
}
static inline void lib_close(lib_db *db) { printf("close\n"); fflush(stdout); free(db); }
static inline void lib_forget(lib_db *db) { db->tables = 0; }
static inline const char *lib_message(lib_db *db) { return db->tables ? "no such table: notes" : NULL; }
static inline const char *lib_text(int code) { return code == 14 ? "unable to open the file" : NULL; }
static inline int lib_exec(lib_db *db, const char *sql, int (*row)(void *ctx, int count, char **values, char **names),
                           void *ctx) {
    char one[] = "one", two[] = "zwei \303\251", name[] = "name", note[] = "note";
    char *names[] = { name, note }, *first[] = { one, NULL }, *second[] = { two, note };
    if (!strcmp(sql, "bad")) return 1;
    return db && (row(ctx, 2, first, names) || row(ctx, 2, second, names) || row(ctx, 2, NULL, names)) ? 4 : 0;
}
static inline int lib_length(const char *text, int length) { return strlen(text) == (size_t)length ? length : -1; }
static inline void lib_log(void (*said)(void *ctx, int code, const char *text), void *ctx) {
    said(ctx, 7, "seven");
    said(ctx, 8, NULL);
}
"""
FACTS = (
    'symbols = ["lib_open", "lib_forget", "lib_length"]\n'
    'error-text = ["lib_message", "lib_text"]\ninfallible = ["lib_length"]\n'
    '[native.bindings.errors]\nint = "nonZero"\n'
    '[native.bindings.resources]\nDatabase = { types = ["lib_db"], release = "lib_close" }\n'
    '[native.bindings.overrides]\nlib_open.parameters = { db = "out" }\nlib_length.parameters = { text = "text:length" }\n'
    '[[native.bindings.callbacks]]\nname = "Row"\nthread = "caller"\nc-result = "int"\nparams = [\n'
    '\t{ name = "ctx", role = "context", c-type = "void *" },\n\t{ name = "count", c-type = "int" },\n'
    '\t{ name = "values", role = "texts", c-type = "char **", length = "count" },\n'
    '\t{ name = "names", role = "texts", c-type = "char **", length = "count" },\n]\n'
    'calls = [{ symbol = "lib_exec", fn = "row", ctx = "ctx" }]\n'
    '[[native.bindings.callbacks]]\nname = "Log"\nthread = "caller"\nparams = [\n'
    '\t{ name = "ctx", role = "context", c-type = "void *" },\n\t{ name = "code", c-type = "int" },\n'
    '\t{ name = "text", role = "text", c-type = "const char *" },\n]\n'
    'calls = [{ symbol = "lib_log", fn = "said", ctx = "ctx" }]\n')
PRINT_ROW = (
    "\tRow row = Row((i32 count, Vector<string?> values, Vector<string?> names) => {\n\t\ttry {\n"
    "\t\t\tstring line = f\"{count}:\";\n"
    "\t\t\tfor name in names {\n\t\t\t\tline = f\"{line} {name || \"-\"}\";\n\t\t\t}\n"
    "\t\t\tfor value in values {\n\t\t\t\tline = f\"{line} {value || \"null\"}\";\n\t\t\t}\n"
    "\t\t\tConsole.print(line);\n\t\t\treturn 0;\n"
    "\t\t} catch (IError error) {\n\t\t\treturn 1;\n\t\t}\n\t});\n\ttry {\n")
DONE = "\t} finally {\n\t\trow.close();\n\t}\n"


class LikeSqlite(Interop):
    """The same shapes in a header of the test, so that it runs on each system."""

    def test_a_callback_takes_rows_of_text(self):
        self.prints(["2: name note one null", "2: name note zwei é note", "2: name note", "close"],
                    FACTS, HEADER,
                    f'void main() {{\n\tDatabase? db = lib_open("notes");\n{PRINT_ROW}'
                    f'\t\tif (db != null) {{\n\t\t\tlib_exec(row, db, "select");\n\t\t}}\n{DONE}}}\n')

    def test_a_callback_takes_a_text(self):
        self.prints(["7 seven", "8 none"], FACTS, HEADER,
                    'void main() {\n\tLog log = Log((i32 code, string? text) => {\n\t\ttry {\n'
                    '\t\t\tConsole.print(f"{code} {text || "none"}");\n\t\t} catch (IError error) {}\n\t});\n'
                    '\ttry {\n\t\tlib_log(log);\n\t} finally {\n\t\tlog.close();\n\t}\n}\n')

    def test_the_length_of_a_text_is_its_own(self):
        self.prints(["7", "0"], FACTS, HEADER,
                    'void main() {\n\tConsole.print(lib_length("zwei é"));\n\tConsole.print(lib_length(""));\n}\n')

    def test_an_error_has_the_text_of_the_library(self):
        self.prints(["lib_exec: no such table: notes (code 1)", "lib_exec: an error of the library (code 1)", "close",
                     "close", "lib_open: unable to open the file (code 14)"],  # C gave an object with that error too
                    FACTS, HEADER,
                    f'void run(Database db) {{\n{PRINT_ROW}'
                    '\t\tlib_exec(row, db, "bad");\n\t} catch (PlatformError error) {\n'
                    f'\t\tConsole.print(error.message());\n{DONE}}}\n\n'
                    'void main() {\n\tDatabase? db = lib_open("notes");\n\tif (db != null) {\n\t\trun(db);\n'
                    '\t\tlib_forget(db);\n\t\trun(db);\n\t}\n\tdb = null;\n'
                    '\ttry {\n\t\tlib_open("locked");\n\t} catch (PlatformError error) {\n'
                    '\t\tConsole.print(error.message());\n\t}\n}\n')

    def test_what_a_manifest_can_say_wrong(self):
        for message, facts in (
                ("'values' needs a 'length', the parameter with the number of texts", FACTS.replace(
                    'c-type = "char **", length = "count" },\n\t{ name = "names"', 'c-type = "char **" },\n\t{ name = "names"')),
                ("'values' with role = 'text' has the C type 'char **'", FACTS.replace(
                    '"values", role = "texts"', '"values", role = "text"')),
                ("'row' of 'lib_exec' takes (void *, int, char **, char **), not (void *, int, char *, char **)",
                 FACTS.replace('"values", role = "texts", c-type = "char **"', '"values", role = "texts", c-type = "char *"')),
                ("'lib_length' in 'error-text' gives no text", FACTS.replace('["lib_message"', '["lib_length"'))):
            with self.subTest(message=message):
                self.refuses(message, facts, HEADER)


class Sqlite(Interop):
    """The Mac's sqlite3. This is all that its author writes: which functions, and what the header doesn't say of them."""

    SDK = Path("/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk")  # that of `nix develop` has no sqlite3.h
    MANIFEST = """
[[native.libraries]]
system = "sqlite3"

[[native.bindings]]
module = "Notes.Sqlite"
sdk-header = ["sqlite3.h"]
symbols = [
	"sqlite3_open", "sqlite3_prepare_v2", "sqlite3_bind_text", "sqlite3_bind_blob", "sqlite3_step", "sqlite3_column_text",
	"sqlite3_column_blob", "sqlite3_column_bytes", "SQLITE_ROW", "SQLITE_DONE",
]
infallible = ["sqlite3_step", "sqlite3_column_bytes"]
error-text = ["sqlite3_errmsg", "sqlite3_errstr"]

[native.bindings.errors]
int = "nonZero"

[native.bindings.resources]
sqlite3 = { release = "sqlite3_close_v2" }
sqlite3_stmt = { release = "sqlite3_finalize" }

[native.bindings.overrides]
sqlite3_open.parameters = { ppDb = "out" }
sqlite3_prepare_v2.parameters = { zSql = "text:nByte", ppStmt = "out", pzTail = "null" }
sqlite3_bind_text.parameters = { arg2 = "text:arg3", arg4 = "constant:SQLITE_TRANSIENT" }
sqlite3_bind_blob.parameters = { arg2 = "buffer:arg3", arg4 = "constant:SQLITE_TRANSIENT" }
sqlite3_column_text.result = "text"
sqlite3_column_blob = { result = "copy", length = "sqlite3_column_bytes" }
sqlite3_exec.parameters = { errmsg = "null" }

[[native.bindings.callbacks]]
name = "SqliteRow"
thread = "caller"
c-result = "int"
params = [
	{ name = "context", role = "context", c-type = "void *" },
	{ name = "count", c-type = "int" },
	{ name = "values", role = "texts", c-type = "char **", length = "count" },
	{ name = "names", role = "texts", c-type = "char **", length = "count" },
]
calls = [{ symbol = "sqlite3_exec", fn = "callback", ctx = "arg3" }]
"""
    PROGRAM = """import Notes.Sqlite;

void run(sqlite3 db) {
	SqliteRow row = SqliteRow((i32 count, Vector<string?> values, Vector<string?> names) => {
		try {
			for (i64 i = 0; i < names.length; i += 1) {
				Console.print(f"{names[i] || ""} = {values[i] || "null"}");
			}
			return 0;
		} catch (IError error) {
			return 1;
		}
	});
	try {
		fill(row, db);
	} finally {
		row.close();
	}
}

void fill(SqliteRow row, sqlite3 db) {
	sqlite3_exec(row, db, "CREATE TABLE notes (title TEXT, body BLOB)");
	sqlite3_stmt? insert = sqlite3_prepare_v2(db, "INSERT INTO notes VALUES (?, ?)");
	if (insert != null) {
		MemoryRange<u8> body = MemoryRange.allocate<u8>(3);
		body[1] = 255;
		body[2] = 7;
		sqlite3_bind_text(insert, 1, "zwei é");
		sqlite3_bind_blob(insert, 2, body);
		body[1] = 1;
		Console.print(sqlite3_step(insert) == SQLITE_DONE());
		try {
			sqlite3_bind_text(insert, 9, "too many");
		} catch (PlatformError error) {
			Console.print(error.message());
		}
	}
	sqlite3_stmt? select = sqlite3_prepare_v2(db, "SELECT title, body, NULL FROM notes");
	if (select != null) {
		while (sqlite3_step(select) == SQLITE_ROW()) {
			string title = sqlite3_column_text(select, 0) || "null";
			string none = sqlite3_column_text(select, 2) || "null";
			MemoryRange<u8> body = sqlite3_column_blob(select, 1);
			Console.print(f"{title}, {none}, {body.length} bytes: {body[0]} {body[1]} {body[2]}");
		}
	}
	sqlite3_exec(row, db, "SELECT title, NULL AS nothing, length(body) AS size FROM notes");
	try {
		sqlite3_prepare_v2(db, "SELECT * FROM missing");
	} catch (PlatformError error) {
		Console.print(error.message());
	}
}

void main() {
	sqlite3? db = sqlite3_open(":memory:");
	if (db != null) {
		run(db);
	}
	try {
		sqlite3_open("/no such folder/notes.db");
	} catch (PlatformError error) {
		Console.print(error.message());
	}
}
"""

    @live_macos
    def test_open_exec_prepare_bind_step_and_read(self):
        if not (self.SDK / "usr" / "include" / "sqlite3.h").is_file():
            self.skipTest(f"no sqlite3.h in {self.SDK}")
        package = self.folder / "Notes"
        package.mkdir()
        core = {"Library.Core": manifests.CORE}
        (package / "btrc.toml").write_text(manifests.manifest("Notes", folders=core) + self.MANIFEST)
        (package / "Program.btrc").write_text(self.PROGRAM)
        with mock.patch.dict(os.environ, SDKROOT=str(self.SDK)):
            result = build.build(package, self.folder / "store", language=ROOT / "spec")
        self.assertEqual([], result.diagnostics)
        ran = subprocess.run([str(result.executable)], capture_output=True, text=True, timeout=60)
        self.assertEqual([
            "true", "sqlite3_bind_text: column index out of range (code 25)", "zwei é, null, 3 bytes: 0 255 7",
            "title = zwei é", "nothing = null", "size = 3", "sqlite3_prepare_v2: no such table: missing (code 1)",
            "sqlite3_open: unable to open database file (code 14)"], ran.stdout.splitlines())
        self.assertEqual((0, ""), (ran.returncode, ran.stderr))


if __name__ == "__main__":
    unittest.main()
