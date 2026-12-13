"""Runtime and cross-target tests for Library.System.FileSystem.DirectoryEnumerator
and zero-allocation LOD/mip downscaling in Library.Media.Image.Pixels.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.runtime.link_plan.native_plan import NativePlanBuilder, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]


DIR_ENUM_AND_MIP_CHECK = r"""
import Library.Core.Bytes;
import Library.Core.Collections.Vector;
import Library.Media.Image.Pixels;
import Library.System.FileSystem;
import Library.System.FileSystem.DirectoryEnumerator;

@blocking(io)
int testDirectoryEnumerator() {
	string root = FileSystem.tempDir("direnum-test-");
	if (root.isEmpty()) { return 10; }

	string subA = PathTools.join(root, "subA");
	string subDeep = PathTools.join(subA, "deep");
	string hiddenDir = PathTools.join(root, ".hidden_dir");
	string blockedDir = PathTools.join(root, "blocked");
	if (FileSystem.mkdirp(subDeep, 0o700) != 0) { return 11; }
	if (FileSystem.mkdirp(hiddenDir, 0o700) != 0) { return 12; }
	if (FileSystem.mkdirp(blockedDir, 0o700) != 0) { return 13; }

	string f0 = PathTools.join(root, "alpha.txt");
	string f1 = PathTools.join(subA, "beta.bin");
	string f2 = PathTools.join(subDeep, "gamma.jpg");
	string fHidden = PathTools.join(root, ".secret");
	string fHiddenInner = PathTools.join(hiddenDir, "inside.txt");
	string fLoop = PathTools.join(subA, "loop_to_root");
	if (!FileSystem.writeText(f0, "hello")) { return 14; }
	if (!FileSystem.writeText(f1, "0123456789")) { return 15; }
	if (!FileSystem.writeText(f2, "photo-bytes-123")) { return 16; }
	if (!FileSystem.writeText(fHidden, "hidden")) { return 17; }
	if (!FileSystem.writeText(fHiddenInner, "hidden-inner")) { return 18; }
	if (FileSystem.symlink(root, fLoop) != 0) { return 19; }

	/* 1. Fast recursive scan: zero stat/lstat syscalls on d_type filesystems,
	 *    and symlink-to-root is reported as DIR_ENTRY_SYMLINK without looping. */
	DirectoryEnumerator fast = DirectoryEnumerator.open(root, true, false, -1, false);
	if (!fast.isOpen()) { FileSystem.removeRecursive(root); return 20; }
	EnumeratedEntry entry = EnumeratedEntry();
	int files = 0;
	int dirs = 0;
	int links = 0;
	bool sawDeep = false;
	bool sawLoop = false;
	while (fast.next(entry)) {
		if (entry.isFile()) { files++; }
		if (entry.isDirectory()) { dirs++; }
		if (entry.isSymlink()) {
			links++;
			if (entry.name == "loop_to_root" && entry.depth == 1) { sawLoop = true; }
		}
		if (entry.name == "gamma.jpg" && entry.depth == 2 && entry.path == f2) { sawDeep = true; }
		if (files + dirs + links > 100) {
			fast.close();
			FileSystem.removeRecursive(root);
			return 21;
		}
	}
	int fastStats = fast.statCallCount();
	int fastVisited = fast.visitedCount();
	fast.close();
	if (!sawDeep || !sawLoop || files != 5 || dirs != 4 || links != 1) {
		FileSystem.removeRecursive(root);
		return 22;
	}
	if (fastStats != 0) {
		FileSystem.removeRecursive(root);
		return 23;
	}
	if (fastVisited != 10) {
		FileSystem.removeRecursive(root);
		return 24;
	}

	/* 2. Metadata scan verifies exact file sizes and non-zero mtime. */
	DirectoryEnumerator meta = DirectoryEnumerator.open(root, true, true, -1, true);
	int metaFiles = 0;
	bool alphaSizeOk = false;
	bool betaSizeOk = false;
	bool gammaSizeOk = false;
	while (meta.next(entry)) {
		if (!entry.hasMetadata) { meta.close(); FileSystem.removeRecursive(root); return 25; }
		if (entry.name.startsWith(".")) { meta.close(); FileSystem.removeRecursive(root); return 26; }
		if (entry.isFile()) {
			metaFiles++;
			if (entry.name == "alpha.txt" && entry.size == 5LL && entry.mtimeSeconds > 0LL) { alphaSizeOk = true; }
			if (entry.name == "beta.bin" && entry.size == 10LL && entry.mtimeSeconds > 0LL) { betaSizeOk = true; }
			if (entry.name == "gamma.jpg" && entry.size == 15LL && entry.mtimeSeconds > 0LL) { gammaSizeOk = true; }
		}
	}
	meta.close();
	if (metaFiles != 3 || !alphaSizeOk || !betaSizeOk || !gammaSizeOk) {
		FileSystem.removeRecursive(root);
		return 27;
	}

	/* 3. Non-recursive / maxDepth=0 scan yields only depth-0 children. */
	DirectoryEnumerator shallow = DirectoryEnumerator.open(root, false, false, 0, true);
	int shallowCount = 0;
	while (shallow.next(entry)) {
		if (entry.depth != 0) { shallow.close(); FileSystem.removeRecursive(root); return 28; }
		shallowCount++;
	}
	shallow.close();
	if (shallowCount != 3) {
		FileSystem.removeRecursive(root);
		return 29;
	}

	/* 4. Batched scan reuses batch vector slots cleanly. */
	DirectoryEnumerator batched = DirectoryEnumerator.open(root, true, false, -1, false);
	Vector<EnumeratedEntry> batch = [];
	int totalBatched = 0;
	int rounds = 0;
	while (true) {
		int got = batched.nextBatch(batch, 3);
		if (got != batch.length) { batched.close(); FileSystem.removeRecursive(root); return 30; }
		if (got == 0) { break; }
		totalBatched += got;
		rounds++;
	}
	batched.close();
	if (totalBatched != 10 || rounds != 4) {
		FileSystem.removeRecursive(root);
		return 31;
	}

	/* 5. Cancellation stops immediately and closes cleanly. */
	string manyDir = PathTools.join(root, "many");
	if (FileSystem.mkdirp(manyDir, 0o700) != 0) { FileSystem.removeRecursive(root); return 32; }
	for (int i = 0; i < 64; i++) {
		if (!FileSystem.writeText(PathTools.join(manyDir, f"item_{i}.dat"), "x")) {
			FileSystem.removeRecursive(root);
			return 33;
		}
	}
	DirectoryEnumerator cancellable = DirectoryEnumerator.open(manyDir, true, false, -1, false);
	int seenBeforeCancel = 0;
	while (seenBeforeCancel < 5 && cancellable.next(entry)) {
		seenBeforeCancel++;
	}
	cancellable.cancel();
	if (!cancellable.isCancelled() || cancellable.next(entry) || !cancellable.isDone() || cancellable.visitedCount() != 5) {
		cancellable.close();
		FileSystem.removeRecursive(root);
		return 34;
	}
	cancellable.close();

	/* 6. Unreadable subdirectory is skipped without aborting sibling files. */
	if (FileSystem.chmod(blockedDir, 0o000) == 0) {
		DirectoryEnumerator partial = DirectoryEnumerator.open(root, true, false, -1, true);
		int seen = 0;
		while (partial.next(entry)) { seen++; }
		int skipped = partial.skippedDirectoryCount();
		partial.close();
		FileSystem.chmod(blockedDir, 0o700);
		if (skipped < 1 || seen < 64) {
			FileSystem.removeRecursive(root);
			return 35;
		}
	}

	/* 7. Missing root path reports closed with non-empty error. */
	DirectoryEnumerator missing = DirectoryEnumerator.open(PathTools.join(root, "does-not-exist"), true, false, -1, false);
	if (missing.isOpen() || !missing.isDone() || missing.lastError().isEmpty() || missing.next(entry)) {
		missing.close();
		FileSystem.removeRecursive(root);
		return 36;
	}
	missing.close();

	FileSystem.removeRecursive(root);
	return 0;
}

int testMipDownscaleZeroAlloc() {
	/* Construct a 128x128 4-quadrant RGBA8 source image. */
	Image src = Image(128, 128);
	src.fillRect(0, 0, 64, 64, RGBA(240, 20, 10, 255));
	src.fillRect(64, 0, 64, 64, RGBA(10, 220, 30, 255));
	src.fillRect(0, 64, 64, 64, RGBA(20, 40, 230, 255));
	src.fillRect(64, 64, 64, 64, RGBA(200, 180, 40, 128));

	/* Single preallocated staging buffer holding tier0 (64x64) + tier1 (32x32) + tier2 (16x16). */
	int tier0Bytes = 64 * 64 * 4;
	int tier1Bytes = 32 * 32 * 4;
	int tier2Bytes = 16 * 16 * 4;
	int tier1Off = tier0Bytes;
	int tier2Off = tier0Bytes + tier1Bytes;
	Bytes staging = Bytes();
	staging.resize(tier0Bytes + tier1Bytes + tier2Bytes);
	int capBefore = staging.capacity;

	/* Downscale Image -> tier0, then chain tier0 -> tier1 -> tier2 inside the SAME buffer. */
	if (!src.downscaleIntoBytes(staging, 64, 64, 0)) { return 50; }
	if (!Image.downscaleRGBA8Into(staging, 64, 64, staging, 32, 32, 0, tier1Off)) { return 51; }
	if (!Image.downscaleRGBA8Into(staging, 32, 32, staging, 16, 16, tier1Off, tier2Off)) { return 52; }
	if (staging.capacity != capBefore) { return 53; }

	/* Reject overlapping ranges in the same buffer. */
	if (Image.downscaleRGBA8Into(staging, 64, 64, staging, 32, 32, 0, 16)) { return 54; }

	/* Verify quadrant pixel accuracy at tier2 (16x16). */
	int q0 = tier2Off + (2 * 16 + 2) * 4;
	int q1 = tier2Off + (2 * 16 + 12) * 4;
	int q2 = tier2Off + (12 * 16 + 2) * 4;
	int q3 = tier2Off + (12 * 16 + 12) * 4;
	if (staging.get(q0) != 240 || staging.get(q0 + 1) != 20 || staging.get(q0 + 2) != 10 || staging.get(q0 + 3) != 255) { return 55; }
	if (staging.get(q1) != 10 || staging.get(q1 + 1) != 220 || staging.get(q1 + 2) != 30 || staging.get(q1 + 3) != 255) { return 56; }
	if (staging.get(q2) != 20 || staging.get(q2 + 1) != 40 || staging.get(q2 + 2) != 230 || staging.get(q2 + 3) != 255) { return 57; }
	if (staging.get(q3) != 200 || staging.get(q3 + 1) != 180 || staging.get(q3 + 2) != 40 || staging.get(q3 + 3) != 128) { return 58; }

	/* Compare arbitrary non-integer reduction (128x128 -> 37x29) against Image.resizeInto. */
	Image refImg = Image(37, 29);
	if (!src.resizeInto(refImg, true)) { return 59; }
	Bytes arbBuf = Bytes();
	arbBuf.resize(37 * 29 * 4);
	if (!src.downscaleIntoBytes(arbBuf, 37, 29, 0)) { return 60; }
	Image checkImg = Image(37, 29);
	if (!checkImg.tryCopyPackedRgbaBytes(arbBuf)) { return 61; }
	if (!checkImg.diff(refImg).exact()) { return 62; }

	/* Pure Span<unsigned char> downscale matches Bytes downscale pixel-for-pixel. */
	unsigned char spanSrc[64 * 64 * 4];
	for (int i = 0; i < 64 * 64 * 4; i++) {
		spanSrc[i] = (unsigned char)staging.get(i);
	}
	unsigned char spanDstInt[16 * 16 * 4];
	if (!Image.downscaleRGBA8SpanInto(Span(spanSrc), 64, 64, Span(spanDstInt), 16, 16)) { return 63; }
	for (int i = 0; i < 16 * 16 * 4; i++) {
		if ((int)spanDstInt[i] != staging.get(tier2Off + i)) { return 64; }
	}
	unsigned char spanDstArb[13 * 11 * 4];
	Bytes bytesDstArb = Bytes();
	bytesDstArb.resize(13 * 11 * 4);
	if (!Image.downscaleRGBA8Into(staging, 64, 64, bytesDstArb, 13, 11, 0, 0)) { return 65; }
	if (!Image.downscaleRGBA8SpanInto(Span(spanSrc), 64, 64, Span(spanDstArb), 13, 11)) { return 66; }
	for (int i = 0; i < 13 * 11 * 4; i++) {
		if ((int)spanDstArb[i] != bytesDstArb.get(i)) { return 67; }
	}

	/* Aspect-preserving tile staging (64x32 -> 32x32 atlas cell) matches Image.fitAspect(32). */
	Image wide = Image(64, 32);
	wide.fillRect(0, 0, 64, 16, RGBA(180, 90, 45, 255));
	wide.fillRect(0, 16, 64, 16, RGBA(30, 140, 210, 255));
	Image refTile = wide.fitAspect(32);
	Bytes tileBuf = Bytes();
	tileBuf.resize(32 * 32 * 4);
	int tileCap = tileBuf.capacity;
	if (!wide.fitAspectIntoBytes(tileBuf, 32, 32, 0)) { return 68; }
	if (tileBuf.capacity != tileCap) { return 69; }
	Image tileCheck = Image(32, 32);
	if (!tileCheck.tryCopyPackedRgbaBytes(tileBuf)) { return 70; }
	if (!tileCheck.diff(refTile).exact()) { return 71; }

	return 0;
}

@blocking(io)
int main() {
	int r1 = testDirectoryEnumerator();
	if (r1 != 0) { return r1; }
	int r2 = testMipDownscaleZeroAlloc();
	if (r2 != 0) { return r2; }
	return 0;
}
"""


def _host_target_label() -> str:
    if sys.platform == "darwin":
        return "macos-aarch64" if os.uname().machine == "arm64" else "macos-x86_64"
    return "linux-x86_64"


def _transpile(source: Path, output_c: Path, target_label: str) -> tuple[subprocess.CompletedProcess, Path]:
    plan_path = output_c.with_suffix(".json")
    cmd = [
        sys.executable,
        "-m",
        "src.compiler.python.main",
        str(source),
        "--strict-imports",
        "--target",
        target_label,
        "--emit-link-plan",
        str(plan_path),
        "--no-cache",
        "-o",
        str(output_c),
    ]
    res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=120)
    return res, plan_path


@pytest.mark.parametrize("sanitize", [False, True])
def test_directory_enumerator_and_mip_downscale_runtime(sanitize: bool, tmp_path: Path) -> None:
    cc = "/usr/bin/clang" if sys.platform == "darwin" and Path("/usr/bin/clang").is_file() else shutil.which("clang")
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "DirEnumMipCheck.btrc"
    source.write_text(DIR_ENUM_AND_MIP_CHECK, encoding="utf-8")
    out_c = tmp_path / "DirEnumMipCheck.c"
    res, plan_path = _transpile(source, out_c, _host_target_label())
    assert res.returncode == 0, res.stderr

    exe = tmp_path / ("DirEnumMipCheck_san" if sanitize else "DirEnumMipCheck")
    compile_flags = ["-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer"] if sanitize else ["-O2"]
    link_flags = ["-fsanitize=address,undefined"] if sanitize else []
    NativePlanBuilder().build(
        plan_path=plan_path,
        generated_c=out_c,
        output=exe,
        cc=cc,
        compile_flags=compile_flags,
        link_flags=link_flags,
    )
    nix_on_apple = {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
    env = {k: v for k, v in os.environ.items() if sys.platform != "darwin" or k not in nix_on_apple}
    if sanitize:
        env["ASAN_OPTIONS"] = "detect_leaks=0:halt_on_error=1"
        env["UBSAN_OPTIONS"] = "print_stacktrace=1:halt_on_error=1"
    run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env=env)
    assert run.returncode == 0, f"exit={run.returncode} stdout={run.stdout!r} stderr={run.stderr!r}"


def test_directory_enumerator_and_mip_downscale_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "DirEnumMipWin.btrc"
    source.write_text(DIR_ENUM_AND_MIP_CHECK, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "DirEnumMipWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "DirEnumMipWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "DirEnumMipWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file() and output.stat().st_size > 0
