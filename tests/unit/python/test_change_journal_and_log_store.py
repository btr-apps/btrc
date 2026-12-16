"""End-to-end runtime and cross-target tests for ChangeJournal, LineIndexedLogStore, and AnsiSpanParser."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]
COMPILE_TIMEOUT = 240
RUN_TIMEOUT = 90

JOURNAL_AND_LOG_CHECK = """\
import Library.Core.Bytes;
import Library.Core.Collections.Vector;
import Library.Core.Text.StringBuilder;
import Library.System.FileSystem.ChangeJournal;
import Library.System.FileSystem.ColumnTable;
import Library.System.FileSystem.LogStore;
import Library.System.FileSystem;

class CountVisitor implements IChangeJournalVisitor {
    public int seen = 0;
    public long long lastSeq = 0LL;
    private int _stopAfter;
    public CountVisitor(int stopAfter = 0) { self._stopAfter = stopAfter; }
    public bool visit(ChangeJournalRecord record) {
        self.seen++;
        self.lastSeq = record.sequence;
        if (self._stopAfter > 0 && self.seen >= self._stopAfter) { return false; }
        return true;
    }
}

@ui
long long enqueueBurstFromUi(ChangeJournal journal, int count) {
    long long last = 0LL;
    for (int i = 0; i < count; i++) {
        last = journal.enqueueText(10 + (i % 4), f"delta-{i}");
    }
    int pending = journal.pendingCount();
    long long latest = journal.latestSequence();
    long long persisted = journal.persistedSequence();
    if (pending < 0 || latest < last || persisted < 0LL) { return -1LL; }
    return last;
}

@ui
int renderVisibleLogRowOnUi(LineIndexedLogStore store, int row, Bytes scratch, Vector<AnsiSpan> spans) {
    int count = store.lineCount();
    if (row < 0 || row >= count) { return -1; }
    int len = store.lineByteLength(row);
    store.copyLineBytes(row, scratch);
    AnsiSpanParser.parseStoreLine(store, row, spans);
    return len >= 0 ? spans.length : -1;
}

int main() {
    string tempRoot = FileSystem.tempDir("btrc-jrn-log-");
    if (tempRoot.isEmpty()) { return 1; }

    /* 1. ChangeJournal: @ui burst enqueue (zero silent drops) + async flush + replay. */
    string journalPath = PathTools.join(tempRoot, "edits.jrn");
    var journal = ChangeJournal.open(journalPath, true);
    if (journal.latestSequence() != 0LL || journal.recovery().hadCorruptTail) { return 2; }
    long long burstLast = enqueueBurstFromUi(journal, 5000);
    if (burstLast != 5000LL) { return 3; }
    journal.flush();
    if (journal.persistedSequence() != 5000LL || journal.pendingCount() != 0) { return 4; }
    /* A v1 frame covers LE sequence 1, kind 10, length 7 and "delta-0".
       Check bytes independently of the reader, which shares the CRC implementation. */
    if (FileSystem.readBytes(journalPath).readU32LE(CHANGE_JOURNAL_HEADER_BYTES + 20) != 0x775E36C9U) { return 51; }
    var allRecs = journal.readAll();
    if (allRecs.length != 5000) { return 5; }
    if (allRecs.get(0).sequence != 1LL || allRecs.get(0).payloadText() != "delta-0") { return 6; }
    if (allRecs.get(4999).sequence != 5000LL || allRecs.get(4999).payloadText() != "delta-4999") { return 7; }

    var earlyVis = CountVisitor(5);
    if (journal.replay(earlyVis) != 5 || earlyVis.lastSeq != 5LL) { return 8; }

    /* 2. Pair ChangeJournal with ColumnTable + atomic checkpoint compaction. */
    string tablePath = PathTools.join(tempRoot, "catalog.table");
    var schema = ColumnTableSchema().add("seq", COLUMN_I64).add("note", COLUMN_STRING);
    var table = ColumnTable.create(tablePath, schema);
    int seqCol = table.column("seq");
    int noteCol = table.column("note");
    for (int i = 0; i < 3000; i++) {
        var r = allRecs.get(i);
        int row = table.appendRow();
        table.setInteger(seqCol, row, r.sequence);
        table.setString(noteCol, row, r.payloadText());
    }
    table.commit();
    table.flush();
    table.close();

    long long sizeBefore = FileSystem.stat(journalPath).size;
    int removed = journal.checkpoint(3000LL);
    long long sizeAfter = FileSystem.stat(journalPath).size;
    if (removed != 3000 || journal.baseSequence() != 3000LL || sizeAfter >= sizeBefore) { return 9; }
    var afterCheckpoint = journal.readAll();
    if (afterCheckpoint.length != 2000 || afterCheckpoint.get(0).sequence != 3001LL || afterCheckpoint.get(1999).sequence != 5000LL) { return 10; }
    long long nextSeq = journal.enqueueFrozen(99, Bytes.fromString("post-checkpoint"));
    if (nextSeq != 5001LL) { return 11; }
    journal.close();

    /* 3. Crash / corruption-tolerant tail recovery (truncated tail & bad CRC). */
    Bytes garbage = Bytes();
    garbage.appendU32LE(0x4A524E4CU);
    garbage.appendU64LE(5002ULL);
    garbage.appendU32LE(1U);
    garbage.appendU32LE(50U); /* truncated: promises 50 bytes, provides 4 */
    garbage.appendU32LE(0x12345678U);
    garbage.append(65);
    garbage.append(66);
    garbage.append(67);
    garbage.append(68);
    if (!FileSystem.appendBytes(journalPath, garbage)) { return 12; }

    var recovered = ChangeJournal.open(journalPath, false);
    var recInfo = recovered.recovery();
    if (!recInfo.hadCorruptTail || recInfo.discardedTailBytes != (long long)garbage.length) { return 13; }
    if (recInfo.validRecords != 2001 || recInfo.lastSequence != 5001LL || recInfo.baseSequence != 3000LL) { return 14; }
    if (recovered.enqueueText(100, "after-repair") != 5002LL) { return 15; }
    recovered.close();

    /* Reopen after repair: must be clean with zero corrupt bytes and record 5002 intact. */
    var cleanReopen = ChangeJournal.open(journalPath, false);
    if (cleanReopen.recovery().hadCorruptTail || cleanReopen.latestSequence() != 5002LL) { return 16; }
    var finalRecs = cleanReopen.readAll();
    if (finalRecs.length != 2002 || finalRecs.get(2001).payloadText() != "after-repair") { return 17; }
    cleanReopen.close();

    /* 4. LineIndexedLogStore: partial streaming, 50k-line ingest, O(1) lookup, search, ring trim, persistence. */
    var logs = LineIndexedLogStore(0, 8192);
    logs.appendText("vm0 login: ");
    if (logs.lineCount() != 1 || logs.lineAt(0) != "vm0 login: ") { return 18; }
    logs.appendText("root\\r\\n[ok] boot done\\npartial");
    if (logs.lineCount() != 3 || logs.lineAt(0) != "vm0 login: root" || logs.lineAt(1) != "[ok] boot done" || logs.lineAt(2) != "partial") { return 19; }
    logs.appendText("-tail\\n");
    if (logs.lineCount() != 3 || logs.lineAt(2) != "partial-tail") { return 20; }

    /* Bulk 50,000-line ingest without per-line string allocations. */
    var bulkStore = LineIndexedLogStore(0, 65536);
    var chunkSb = StringBuilder();
    for (int i = 0; i < 500; i++) {
        chunkSb.append(f"line-batch-{i}: payload value\\n");
    }
    Bytes chunkBytes = Bytes.fromString(chunkSb.toString());
    for (int b = 0; b < 100; b++) {
        bulkStore.appendBytes(chunkBytes);
    }
    if (bulkStore.lineCount() != 50000 || bulkStore.totalLinesIngested() != 50000LL) { return 21; }
    if (bulkStore.lineAt(0) != "line-batch-0: payload value" || bulkStore.lineAt(49999) != "line-batch-499: payload value") { return 22; }

    Vector<int> matches = [];
    int hitCount = bulkStore.searchSubstring("LINE-BATCH-42:", matches, false, 10, 0);
    if (hitCount != 10 || matches.get(0) != 42 || matches.get(1) != 542) { return 23; }

    /* Bounded memory ring eviction preserves monotonic firstLineIndex & newest rows. */
    var bounded = LineIndexedLogStore(4096, 4096);
    for (int i = 0; i < 400; i++) {
        bounded.appendText(f"bounded-entry-{i}-0123456789abcdef0123456789abcdef\\n");
    }
    if (bounded.totalBytes() > 4096 || bounded.firstLineIndex() <= 0LL || bounded.totalLinesIngested() != 400LL) { return 24; }
    string lastBounded = bounded.lineAt(bounded.lineCount() - 1);
    if (lastBounded != "bounded-entry-399-0123456789abcdef0123456789abcdef") { return 25; }

    /* Save & reload round-trip. */
    string logFile = PathTools.join(tempRoot, "console.log");
    if (!bounded.saveToFile(logFile)) { return 26; }
    var reloaded = LineIndexedLogStore.loadFromFile(logFile, 0);
    if (reloaded.lineCount() != bounded.lineCount() || reloaded.lineAt(reloaded.lineCount() - 1) != lastBounded) { return 27; }

    /* 5. Zero-copy AnsiSpanParser (standard, bright, 256-color, 24-bit RGB, OSC/CSI strip, carry-over, @ui). */
    var ansiStore = LineIndexedLogStore(0, 1024);
    string esc = "\\x1b";
    string bel = "\\x07";
    string line0 = f"{esc}]0;vm-console{bel}{esc}[2Jplain {esc}[1;31mERR{esc}[22;38;5;208mWARN{esc}[38;2;10;20;30;48;2;1;2;3;3;4mRGB{esc}[0m tail";
    string line1 = f"{esc}[92;44mGREEN_START";
    string line2 = f"CONTINUED{esc}[0m";
    ansiStore.appendText(f"{line0}\\n{line1}\\n{line2}\\n");

    Bytes uiScratch = Bytes();
    Vector<AnsiSpan> spans = [];
    int spanCount = renderVisibleLogRowOnUi(ansiStore, 0, uiScratch, spans);
    if (spanCount != 5) { return 28; }
    string raw0 = ansiStore.lineAt(0);
    if (raw0.substring(spans.get(0).start, spans.get(0).length) != "plain " || spans.get(0).fgKind != (int)ANSI_COLOR_DEFAULT) { return 29; }
    if (raw0.substring(spans.get(1).start, spans.get(1).length) != "ERR" || !spans.get(1).bold || spans.get(1).fgKind != (int)ANSI_COLOR_STANDARD || spans.get(1).fg != 1) { return 30; }
    if (raw0.substring(spans.get(2).start, spans.get(2).length) != "WARN" || spans.get(2).bold || spans.get(2).fgKind != (int)ANSI_COLOR_INDEXED || spans.get(2).fg != 208) { return 31; }
    int expectedFgRgb = (10 << 16) | (20 << 8) | 30;
    int expectedBgRgb = (1 << 16) | (2 << 8) | 3;
    if (raw0.substring(spans.get(3).start, spans.get(3).length) != "RGB"
        || spans.get(3).fgKind != (int)ANSI_COLOR_RGB || spans.get(3).fg != expectedFgRgb
        || spans.get(3).bgKind != (int)ANSI_COLOR_RGB || spans.get(3).bg != expectedBgRgb
        || !spans.get(3).italic || !spans.get(3).underline) { return 32; }
    if (raw0.substring(spans.get(4).start, spans.get(4).length) != " tail" || spans.get(4).fgKind != (int)ANSI_COLOR_DEFAULT || spans.get(4).italic) { return 33; }
    if (AnsiSpanParser.stripAnsi(line0) != "plain ERRWARNRGB tail") { return 34; }

    /* Multi-line style carry-over from line 1 to line 2. */
    AnsiStyle carry = AnsiSpanParser.parseStoreLine(ansiStore, 1, spans);
    if (spans.length != 1 || carry.fgKind != (int)ANSI_COLOR_STANDARD || carry.fg != 10 || carry.bg != 4) { return 35; }
    AnsiStyle after = AnsiSpanParser.parseStoreLine(ansiStore, 2, spans, carry);
    if (spans.length != 1 || spans.get(0).fg != 10 || spans.get(0).bg != 4 || after.fgKind != (int)ANSI_COLOR_DEFAULT) { return 36; }

    FileSystem.removeRecursive(tempRoot);
    print("PASS: ChangeJournal, LineIndexedLogStore, and AnsiSpanParser");
    return 0;
}
"""


def _transpile(source: Path, output: Path, target_text: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    plan = output.with_suffix(".json")
    env = {
        **os.environ,
        "BTRC_CACHE_DIR": str(output.parent / f"cache-{target_text}"),
        "BTRC_HOME": str(ROOT / "src"),
    }
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "src.compiler.python.main",
            str(source),
            "--strict-imports",
            "--target",
            target_text,
            "--emit-link-plan",
            str(plan),
            "--no-cache",
            "-o",
            str(output),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
    )
    return res, plan


def _plain_macos_env() -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("DYLD_", "Malloc")):
            env.pop(key, None)
    return env


def _host_target() -> str:
    target = PackageTarget.parse(None)
    return f"{target.operating_system}-{target.architecture}"


def _compiler_path(name: str) -> str | None:
    if name == "gcc":
        for candidate in ("gcc", "gcc-14", "gcc-13", "gcc-12"):
            found = shutil.which(candidate)
            if found:
                probe = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=10)
                if "clang" not in probe.stdout.lower():
                    return found
        return None
    if sys.platform == "darwin" and Path("/usr/bin/clang").is_file():
        return "/usr/bin/clang"
    return shutil.which("clang")


@pytest.mark.parametrize(
    ("compiler_name", "sanitize"),
    [
        ("gcc", False),
        ("clang", False),
        ("clang", True),
    ],
)
def test_change_journal_and_log_store_end_to_end(tmp_path: Path, compiler_name: str, sanitize: bool) -> None:
    cc = _compiler_path(compiler_name)
    if not cc:
        pytest.skip(f"{compiler_name} unavailable")
    source = tmp_path / "JournalLogCheck.btrc"
    source.write_text(JOURNAL_AND_LOG_CHECK, encoding="utf-8")
    c_path = tmp_path / "JournalLogCheck.c"
    res, plan_path = _transpile(source, c_path, _host_target())
    assert res.returncode == 0, res.stderr

    executable = tmp_path / "JournalLogCheck"
    compile_flags = ["-O2"]
    link_flags: list[str] = []
    if sanitize:
        compile_flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
        link_flags = ["-fsanitize=address,undefined"]
    NativePlanBuilder().build(
        plan_path=plan_path,
        generated_c=c_path,
        output=executable,
        cc=cc,
        compile_flags=compile_flags,
        link_flags=link_flags,
    )
    ran = subprocess.run(
        [str(executable)],
        capture_output=True,
        text=True,
        timeout=RUN_TIMEOUT,
        env=_plain_macos_env(),
    )
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: ChangeJournal, LineIndexedLogStore, and AnsiSpanParser\n"
    assert ran.stderr == ""


def test_change_journal_and_log_store_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "JournalLogWin.btrc"
    source.write_text(JOURNAL_AND_LOG_CHECK, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "JournalLogWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "JournalLogWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "JournalLogWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()
