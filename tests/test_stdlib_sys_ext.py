"""End-to-end build, E0146 parity, E0141 @closes, security, and live execution tests
for `Library.System/{FUSE, CloudFiles, Daemon}`.

From the repository root:
    nix develop -c python3 -B -m unittest tests/test_stdlib_sys_ext.py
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


def _run_prog(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System")) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "HwSysTest"
        pkg.mkdir()
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package HwSysTest;\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        if res.diagnostics:
            raise AssertionError("\n".join(res.diagnostics))
        proc = subprocess.run([res.executable], check=True, capture_output=True, text=True, timeout=30)
        return proc.stdout.splitlines()


def _build_diags(code: str, deps: tuple[str, ...] = ("Library.Core", "Library.System")) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "NegCheck"
        pkg.mkdir()
        dep_lines = "\n".join(f"dependency {d};" for d in deps)
        (pkg / "package.btrd").write_text(f"package NegCheck;\n{dep_lines}\n")
        (pkg / "Main.btrc").write_text(code)
        res = build(pkg, td / "store", jobs=2)
        return list(res.diagnostics)


def _build_temp_table_pkg(schema_src: str, emit_src: str, module: str, main_src: str) -> list[str]:
    with tempfile.TemporaryDirectory() as raw:
        td = Path(raw)
        pkg = td / "NegTable"
        (pkg / "tables").mkdir(parents=True)
        (pkg / "package.btrd").write_text("package NegTable;\ndependency Library.Core;\n")
        (pkg / "btrc.toml").write_text(
            f'[[generate]]\nmodule = "{module}"\nschema = ["tables/s.btrd"]\ntemplate = "tables/e.btrd"\n'
        )
        (pkg / "tables" / "s.btrd").write_text(schema_src)
        (pkg / "tables" / "e.btrd").write_text(emit_src)
        (pkg / "Main.btrc").write_text(main_src)
        res = build(pkg, td / "store", jobs=2)
        return list(res.diagnostics)


class TestLibrarySystemAdvanced(unittest.TestCase):
    def test_fuse_fs_op_tables_complete_negative_e0146(self):
        schema_text = (ROOT / "stdlib/System/tables/fs_ops.btrd").read_text()
        emit_text = (ROOT / "stdlib/System/tables/fs_ops_emit.btrd").read_text()
        main_src = "import NegTable.FsOpTables;\nvoid main() { Console.print(fsOpCount()); }\n"

        missing = schema_text.replace('@row("macos_fskit", selector = "volumeStatistics", protocol = "FSVolumeOperations") row StatFs;\n', "")
        diags = _build_temp_table_pkg(missing, emit_text, "NegTable.FsOpTables", main_src)
        self.assertTrue(any("E0146" in d and "missing row" in d for d in diags), diags)

        extra = schema_text + '@row("windows_projfs", callback = "Extra", supported = "true") row BogusOp;\n'
        diags2 = _build_temp_table_pkg(extra, emit_text, "NegTable.FsOpTables", main_src)
        self.assertTrue(any("E0146" in d and "extra row" in d for d in diags2), diags2)

    def test_fuse_v7_wire_protocol_and_memory_fs(self):
        lines = _run_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Bytes.Bytes;
import Library.System.FUSE.FsOpTables;
import Library.System.FUSE.Fuse;
import Library.System.FUSE.FusePackets;

MemoryRange<u8> makeReq(u32 opcode, u64 unique, u64 nodeid, MemoryRange<u8>? payload = null) {
	i64 pLen = payload.length || 0;
	i64 total = FuseInHeader.byteSize() + pLen;
	ByteBuffer buf = ByteBuffer(total);
	buf.writeBytes(FuseInHeader(u32(total), opcode, unique, nodeid, 1000, 1000, 42, 0).encode());
	if (payload != null && pLen > 0) {
		buf.writeBytes(payload);
	}
	return buf.toMemoryRange();
}

MemoryRange<u8> cstr(string s) {
	ByteBuffer b = ByteBuffer(s.length + 1);
	b.writeString(s);
	b.writeU8(0);
	return b.toMemoryRange();
}

void main() {
	// Tables & ABI sizes + overflow-free FuseAttr.toWire() (Major #8)
	Console.print(fsOpCount() == 19 && fsOpLinuxFuseOpcode(FsOpKind.Create) == 35 && fsOpFromLinuxFuseOpcode(28) == FsOpKind.ReadDir);
	Console.print(FuseInHeader.byteSize() == 40 && FuseOutHeader.byteSize() == 16 && FuseInitOut.byteSize() == 64 && FuseDirentHeader.byteSize() == 24);
	FuseAttr maxAttr = FuseAttr(2, U64_MAX, u32(FuseFileMode.RegularFile) | 0o644);
	Console.print(maxAttr.isFile && !maxAttr.isDir && maxAttr.toWire().blocks == ((U64_MAX - u64(1)) / u64(512)) + u64(1));

	MemoryFuseFS fs = MemoryFuseFS();
	FuseDispatcher disp = FuseDispatcher(fs);

	// Reject incompatible FUSE major != 7 (Major #9), then accept major == 7
	MemoryRange<u8> badInit = disp.dispatch(makeReq(u32(FuseLifecycleOpcode.Init), 1, 0, FuseInitIn(6, 0, 65536, 0).encode()));
	Console.print(FuseOutHeader.decode(badInit, 0).error == -i32(FuseErrno.EInval) && !disp.initialized);

	MemoryRange<u8> initReply = disp.dispatch(makeReq(u32(FuseLifecycleOpcode.Init), 2, 0, FuseInitIn(7, 38, 65536, 0).encode()));
	FuseInitOut initOut = FuseInitOut.decode(initReply, 16);
	Console.print(disp.initialized && FuseOutHeader.decode(initReply, 0).error == 0 && initOut.major == 7 && initOut.minor == 31);

	// Reject "." and ".." in extractCString (Major #9)
	MemoryRange<u8> dotLookup = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Lookup), 3, 1, cstr(".")));
	MemoryRange<u8> dotdotLookup = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Lookup), 4, 1, cstr("..")));
	Console.print(FuseOutHeader.decode(dotLookup, 0).error == -i32(FuseErrno.EInval) && FuseOutHeader.decode(dotdotLookup, 0).error == -i32(FuseErrno.EInval));

	// Create, Write, Read (via copyRange), Lookup, ReadDir
	ByteBuffer crPay = ByteBuffer();
	crPay.writeBytes(FuseCreateIn(0, 0o644, 0, 0).encode());
	crPay.writeBytes(cstr("hello.txt"));
	MemoryRange<u8> crReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Create), 5, 1, crPay.toMemoryRange()));
	FuseEntryOutHeader crEnt = FuseEntryOutHeader.decode(crReply, 16);
	FuseOpenOut crOpen = FuseOpenOut.decode(crReply, 16 + FuseEntryOutHeader.byteSize() + FuseAttrWire.byteSize());
	MemoryRange<u8> body = Bytes.fromString("hello fuse!");
	ByteBuffer wPay = ByteBuffer(40 + body.length);
	wPay.writeBytes(FuseWriteIn(crOpen.fh, 0, u32(body.length), 0, 0, 0, 0).encode());
	wPay.writeBytes(body);
	MemoryRange<u8> wReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Write), 6, crEnt.nodeid, wPay.toMemoryRange()));
	MemoryRange<u8> rReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Read), 7, crEnt.nodeid, FuseReadIn(crOpen.fh, 6, 32, 0, 0, 0, 0).encode()));
	FuseOutHeader rHdr = FuseOutHeader.decode(rReply, 0);
	Console.print(FuseWriteOut.decode(wReply, 16).size == 11 && Bytes.toString(rReply.slice(16, i64(rHdr.len) - 16)) == "fuse!");

	MemoryRange<u8> rdReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.ReadDir), 8, 1, FuseReadIn(1, 0, 4096, 0, 0, 0, 0).encode()));
	FuseDirentHeader dent = FuseDirentHeader.decode(rdReply, 16);
	Console.print(dent.ino == crEnt.nodeid && Bytes.toString(rdReply.slice(40, i64(dent.namelen))) == "hello.txt" && dent.entryType == u32(FuseEntryType.RegularFile));

	// Blocker #6: Reject directory cycle (move parent into child) AND cross-type rename overwrite (dir <-> file)
	ByteBuffer mkA = ByteBuffer();
	mkA.writeBytes(FuseMkdirIn(0o755, 0).encode());
	mkA.writeBytes(cstr("dirA"));
	u64 dirAIno = FuseEntryOutHeader.decode(disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.MkDir), 9, 1, mkA.toMemoryRange())), 16).nodeid;
	ByteBuffer mkB = ByteBuffer();
	mkB.writeBytes(FuseMkdirIn(0o755, 0).encode());
	mkB.writeBytes(cstr("dirB"));
	u64 dirBIno = FuseEntryOutHeader.decode(disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.MkDir), 10, dirAIno, mkB.toMemoryRange())), 16).nodeid;

	// Cycle: rename dirA (under 1) into dirB (descendant of dirA) -> -EINVAL
	ByteBuffer cycPay = ByteBuffer();
	cycPay.writeBytes(FuseRenameIn(dirBIno).encode());
	cycPay.writeBytes(cstr("dirA"));
	cycPay.writeBytes(cstr("loop"));
	MemoryRange<u8> cycReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 11, 1, cycPay.toMemoryRange()));
	Console.print(FuseOutHeader.decode(cycReply, 0).error == -i32(FuseErrno.EInval));

	// Cross-type: dir over file -> -ENOTDIR, file over dir -> -EISDIR
	ByteBuffer dOverF = ByteBuffer();
	dOverF.writeBytes(FuseRenameIn(1).encode());
	dOverF.writeBytes(cstr("dirA"));
	dOverF.writeBytes(cstr("hello.txt"));
	MemoryRange<u8> dOverFReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 12, 1, dOverF.toMemoryRange()));
	ByteBuffer fOverD = ByteBuffer();
	fOverD.writeBytes(FuseRenameIn(1).encode());
	fOverD.writeBytes(cstr("hello.txt"));
	fOverD.writeBytes(cstr("dirA"));
	MemoryRange<u8> fOverDReply = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Rename), 13, 1, fOverD.toMemoryRange()));
	Console.print(FuseOutHeader.decode(dOverFReply, 0).error == -i32(FuseErrno.ENotDir) && FuseOutHeader.decode(fOverDReply, 0).error == -i32(FuseErrno.EIsDir));

	// Valid unlink + rmdir + StatFs + malformed frame rejection
	MemoryRange<u8> ulOk = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Unlink), 14, 1, cstr("hello.txt")));
	MemoryRange<u8> rmdChild = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.RmDir), 15, dirAIno, cstr("dirB")));
	MemoryRange<u8> rmdParent = disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.RmDir), 16, 1, cstr("dirA")));
	Console.print(FuseOutHeader.decode(ulOk, 0).error == 0 && FuseOutHeader.decode(rmdChild, 0).error == 0 && FuseOutHeader.decode(rmdParent, 0).error == 0);

	bool badTrunc = false;
	try { disp.dispatch(MemoryRange.allocate<u8>(20)); } catch (FormatError e) { badTrunc = true; }
	bool badWritePay = false;
	try { disp.dispatch(makeReq(fsOpLinuxFuseOpcode(FsOpKind.Write), 17, 1, FuseWriteIn(1, 0, 100, 0, 0, 0, 0).encode())); } catch (FormatError e) { badWritePay = true; }
	Console.print(badTrunc && badWritePay);
}
""")
        self.assertEqual(lines, ["true"] * 12)

    def test_cloud_files_sync_engine_and_state_machine(self):
        lines = _run_prog("""import Library.System.CloudFiles.CloudFiles;
import Library.System.CloudFiles.CloudTables;

void main() {
	// Blocker #5: Error -> Evicted removed from transition matrix
	Console.print(!canTransition(SyncState.Error, SyncState.Evicted));
	Console.print(!canTransition(SyncState.Modified, SyncState.Evicted));
	Console.print(canTransition(SyncState.Hydrated, SyncState.Evicted));

	CloudSyncEngine eng = CloudSyncEngine(ConflictPolicy.KeepBoth);
	// Major #10 & Round-3: invalid & non-canonical paths must fail before polluting journal
	bool badReg = false;
	try { eng.registerPlaceholder("../escape.txt", 1, 10, 100, "h"); } catch (InvalidArgumentError e) { badReg = true; }
	bool badTrail = false;
	try { CloudItem("docs/v1.2/", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badTrail = true; }
	bool badDot = false;
	try { CloudItem(".", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badDot = true; }
	bool badNonCanon = false;
	try { CloudItem("a//b", "h", 1, 10, 100); } catch (InvalidArgumentError e) { badNonCanon = true; }
	Console.print(badReg && badTrail && badDot && badNonCanon && eng.trackedCount == 0 && eng.journalEntries().length == 0);

	eng.registerPlaceholder("docs/report.md", 1, 128, 1000, "h1");
	eng.beginHydration("docs/report.md");

	// Blocker #3: cannot call completeUpload while Hydrating!
	bool badCrossUpload = false;
	try { eng.completeUpload("docs/report.md", 2); } catch (StateError e) { badCrossUpload = true; }
	Console.print(badCrossUpload);

	eng.completeHydration("docs/report.md", "h1", 128);
	eng.markLocalModified("docs/report.md", "h2", 140, 1010);
	eng.beginUpload("docs/report.md");

	// Blocker #3: cannot call completeHydration while Uploading!
	bool badCrossHydrate = false;
	try { eng.completeHydration("docs/report.md", "h2", 140); } catch (StateError e) { badCrossHydrate = true; }
	Console.print(badCrossHydrate);

	// Blocker #5: dirty item failing to Error can NEVER be evicted via Error -> Evicted!
	eng.failOperation("docs/report.md", "network timeout");
	bool blockedErrorEvict = false;
	try { eng.evict("docs/report.md"); } catch (StateError e) { blockedErrorEvict = true; }
	Console.print(blockedErrorEvict);

	// Recover via Error -> Uploading -> Hydrated -> Evicted
	eng.beginUpload("docs/report.md");
	eng.completeUpload("docs/report.md", 2);
	eng.evict("docs/report.md");
	CloudItem? afterEvict = eng.item("docs/report.md");
	Console.print(afterEvict != null && afterEvict.state == SyncState.Evicted && eng.committedJournalCount == 9);

	// Blocker #4: empty contentHash must NEVER be treated as equal (no silent data loss)
	Map<string, CloudItem> baseSnap = Map<string, CloudItem>();
	Map<string, CloudItem> localSnap = Map<string, CloudItem>();
	Map<string, CloudItem> remoteSnap = Map<string, CloudItem>();

	baseSnap["empty_hash.txt"] = CloudItem("empty_hash.txt", "h0", 1, 10, 100, SyncState.Hydrated);
	localSnap["empty_hash.txt"] = CloudItem("empty_hash.txt", "", 1, 10, 101, SyncState.Modified);
	remoteSnap["empty_hash.txt"] = CloudItem("empty_hash.txt", "", 2, 10, 102, SyncState.Hydrated);

	// Major #10: colliding conflict-copy path disambiguation (-2)
	baseSnap["note.txt"] = CloudItem("note.txt", "hN0", 1, 10, 100, SyncState.Hydrated);
	localSnap["note.txt"] = CloudItem("note.txt", "hN_loc", 1, 12, 105, SyncState.Modified);
	remoteSnap["note.txt"] = CloudItem("note.txt", "hN_rem", 2, 14, 106, SyncState.Hydrated);
	localSnap["note.conflict-local.txt"] = CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated);
	baseSnap["note.conflict-local.txt"] = CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated);
	remoteSnap["note.conflict-local.txt"] = CloudItem("note.conflict-local.txt", "hExist", 1, 4, 100, SyncState.Hydrated);

	// Major #10: edit-vs-delete under KeepBoth must keep surviving edit without bogus conflict copy
	baseSnap["edit_del.txt"] = CloudItem("edit_del.txt", "hED0", 1, 10, 100, SyncState.Hydrated);
	localSnap["edit_del.txt"] = CloudItem("edit_del.txt", "hED_loc", 1, 20, 108, SyncState.Modified);

	i64 journalBefore = eng.committedJournalCount;
	SyncPlan plan = eng.reconcile(baseSnap, localSnap, remoteSnap);
	Console.print(eng.committedJournalCount == journalBefore && plan.conflictCount == 3);
	Console.print(plan.actions[0].path == "edit_del.txt" && plan.actions[0].kind == SyncActionKind.ResolveConflictKeepLocal && plan.actions[0].conflictCopyPath.isEmpty);
	Console.print(plan.actions[1].path == "empty_hash.txt" && plan.actions[1].kind == SyncActionKind.ResolveConflictKeepBoth);
	Console.print(plan.actions[2].path == "note.txt" && plan.actions[2].conflictCopyPath == "note.conflict-local-2.txt");

	// Manual conflict policy transitions tracked item cleanly via canTransition
	CloudSyncEngine manEng = CloudSyncEngine(ConflictPolicy.Manual);
	manEng.registerPlaceholder("note.txt", 1, 10, 100, "hN0");
	SyncPlan manPlan = manEng.reconcile(baseSnap, localSnap, remoteSnap);
	CloudItem? cItem = manEng.item("note.txt");
	Console.print(manPlan.actions[2].kind == SyncActionKind.FlagManualConflict && cItem != null && cItem.state == SyncState.Conflict);
}
""")
        self.assertEqual(lines, ["true"] * 13)

    def test_daemon_frames_descriptors_security_and_lifecycle(self):
        lines = _run_prog("""import Library.Core.Bytes.Ascii;
import Library.Core.Bytes.CodecOps;
import Library.System.Daemon.Daemon;
import Library.System.Daemon.DaemonTables;

MemoryRange<u8> rawFrame(string jsonText) {
	MemoryRange<u8> body = jsonText.toBytes();
	MemoryRange<u8> wire = MemoryRange.allocate<u8>(4 + body.length);
	CodecOps.writeU32BE(wire, 0, u32(body.length));
	wire.copyRange(4, body, 0, body.length);
	return wire;
}

void main() {
	// DaemonFrame round-trip + U32_MAX cap + i32 code range check (Major #11)
	DaemonFrame req = DaemonFrame(DaemonMessageKind.Ping, 42, "hello \\"world\\"");
	MemoryRange<u8> wire = req.encode();
	DaemonFrame dec = DaemonFrame.decode(wire);
	Console.print(dec.kind == DaemonMessageKind.Ping && dec.requestId == 42 && dec.payload == "hello \\"world\\"");

	bool errOversize = false;
	try { DaemonFrame.decode(wire, 8); } catch (FormatError e) { errOversize = true; }
	bool errHugeCap = false;
	try { req.encode(i64(U32_MAX) + 1); } catch (InvalidArgumentError e) { errHugeCap = true; }
	bool errCodeRange = false;
	try { DaemonFrame.decode(rawFrame("{\\"kind\\":\\"error\\",\\"id\\":1,\\"code\\":9999999999}")); } catch (FormatError e) { errCodeRange = true; }
	Console.print(errOversize && errHugeCap && errCodeRange);

	// Blocker #2: XML escaping, systemd ExecStart $VAR doubling, Environment non-doubling, trailing backslash & leading '-' rejection
	DaemonConfig cfg = DaemonConfig("com.btrc.sync", "/opt/btrc/bin/worker", "Sync <Main> 100%", "/var/lib/btrc");
	cfg.arguments.push("--expr=$HOME/data");
	cfg.environment["TOKEN"] = "$RAW_DOLLAR%1";

	string plist = ServiceDescriptorGenerator.generate(ServiceBackend.Launchd, cfg);
	Console.print(plist.contains("<string>com.btrc.sync</string>") && plist.contains("<string>--expr=$HOME/data</string>"));
	string unit = ServiceDescriptorGenerator.generate(ServiceBackend.Systemd, cfg);
	Console.print(unit.contains("Description=Sync <Main> 100%%") && unit.contains("ExecStart=\\"/opt/btrc/bin/worker\\" \\"--expr=$$HOME/data\\"") && unit.contains("Environment=\\"TOKEN=$RAW_DOLLAR%%1\\""));

	bool errCtrlXml = false;
	try { ServiceDescriptorGenerator.escapeXml("bad" + string.fromByte(0x07)); } catch (InvalidArgumentError e) { errCtrlXml = true; }
	bool errTrailingSlash = false;
	try { ServiceDescriptorGenerator.escapeSystemdDirective("line\\\\"); } catch (InvalidArgumentError e) { errTrailingSlash = true; }
	bool errLeadingDashWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "-/tmp")); } catch (InvalidArgumentError e) { errLeadingDashWd = true; }
	bool errSpacedDashWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", " -/tmp")); } catch (InvalidArgumentError e) { errSpacedDashWd = true; }
	bool errTildeWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "~")); } catch (InvalidArgumentError e) { errTildeWd = true; }
	bool errTildeSubWd = false;
	try { ServiceDescriptorGenerator.generateSystemdUnit(DaemonConfig("svc", "/bin/true", "d", "~/work")); } catch (InvalidArgumentError e) { errTildeSubWd = true; }
	Console.print(errCtrlXml && errTrailingSlash && errLeadingDashWd && errSpacedDashWd && errTildeWd && errTildeSubWd);

	// Blocker #1: MSVCRT backslash-run doubling + strict Windows SCM .cmd injection rejection
	string msvcrt = ServiceDescriptorGenerator.escapeWindowsArg("C:\\\\dir\\\\\\"x\\\\");
	Console.print(msvcrt == "\\"C:\\\\dir\\\\\\\\\\\\\\"x\\\\\\\\\\"");

	DaemonConfig winCfg = DaemonConfig("com.btrc.worker-1", "C:\\\\opt\\\\worker.exe", "BTRC Worker");
	winCfg.arguments.push("--mode=fast");
	string scm = ServiceDescriptorGenerator.generate(ServiceBackend.WindowsService, winCfg);
	Console.print(scm == "sc.exe create com.btrc.worker-1 binPath= \\"C:\\\\opt\\\\worker.exe --mode=fast\\" start= auto DisplayName= \\"BTRC Worker\\"");

	bool errWinLabel = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("bad&svc", "C:\\\\app.exe")); } catch (InvalidArgumentError e) { errWinLabel = true; }
	bool errWinMeta = false;
	DaemonConfig metaCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	metaCfg.arguments.push("x&calc.exe");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(metaCfg); } catch (InvalidArgumentError e) { errWinMeta = true; }
	bool errWinPct = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("ok.svc", "C:\\\\app.exe", "100%")); } catch (InvalidArgumentError e) { errWinPct = true; }
	bool errWinQuote = false;
	DaemonConfig qCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	qCfg.arguments.push("a\\"b");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(qCfg); } catch (InvalidArgumentError e) { errWinQuote = true; }
	bool errWinSpaceExe = false;
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(DaemonConfig("ok.svc", "C:\\\\Program Files\\\\app.exe")); } catch (InvalidArgumentError e) { errWinSpaceExe = true; }
	bool errWinEmptyArg = false;
	DaemonConfig emptyArgCfg = DaemonConfig("ok.svc", "C:\\\\app.exe");
	emptyArgCfg.arguments.push("");
	try { ServiceDescriptorGenerator.generateWindowsScmCommand(emptyArgCfg); } catch (InvalidArgumentError e) { errWinEmptyArg = true; }
	Console.print(errWinLabel && errWinMeta && errWinPct && errWinQuote && errWinSpaceExe && errWinEmptyArg);

	// DaemonLifecycle computed properties + Shutdown in Failed returns Error frame (Major #11)
	DaemonLifecycle life = DaemonLifecycle(cfg);
	try {
		Console.print(life.state == DaemonState.Created && !life.isHealthy && !life.isClosed);
		life.start();
		Console.print(life.state == DaemonState.Running && life.recordHealthCheck() && life.healthChecks == 1);
		DaemonFrame pong = life.handleFrame(DaemonFrame(DaemonMessageKind.Ping, 1));
		DaemonFrame rel = life.handleFrame(DaemonFrame(DaemonMessageKind.Reload, 2));
		Console.print(pong.kind == DaemonMessageKind.Pong && rel.kind == DaemonMessageKind.Reload && life.reloads == 1 && life.requestsHandled == 2);
		life.fail("disk full");
		DaemonFrame sdFail = life.handleFrame(DaemonFrame(DaemonMessageKind.Shutdown, 3));
		Console.print(life.failureReason == "disk full" && sdFail.kind == DaemonMessageKind.Error && sdFail.errorCode == i32(DaemonErrorCode.InvalidState));
	} finally {
		life.close();
	}

	// Throwing-path cleanup on DaemonLifecycle
	bool caughtLifeThrow = false;
	DaemonLifecycle life2 = DaemonLifecycle(cfg);
	try {
		try {
			life2.reload();
		} finally {
			life2.close();
		}
	} catch (StateError e) {
		caughtLifeThrow = true;
	}
	Console.print(caughtLifeThrow);
}
""")
        self.assertEqual(lines, ["true"] * 13)

    def test_closes_obligations_enforced_e0141_all_four_resources(self):

    def test_closes_obligations_enforced_e0141_daemon_lifecycle(self):
        leak_src = (
            'import Library.System.Daemon.Daemon;\nvoid main() {\n'
            '\tDaemonLifecycle l = DaemonLifecycle(DaemonConfig("svc", "/bin/true"));\n'
            '\tl.start();\n}\n'
        )
        diags = _build_diags(leak_src, deps=("Library.Core", "Library.System"))
        self.assertTrue(any("E0141" in d for d in diags), diags)
        dbl_src = (
            'import Library.System.Daemon.Daemon;\nvoid main() {\n'
            '\tDaemonLifecycle l = DaemonLifecycle(DaemonConfig("svc", "/bin/true"));\n'
            '\tl.close();\n\tl.close();\n}\n'
        )
        diags2 = _build_diags(dbl_src, deps=("Library.Core", "Library.System"))
        self.assertTrue(any("E0141" in d for d in diags2), diags2)


if __name__ == "__main__":
    unittest.main()
