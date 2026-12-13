"""Zero-allocation hot-path tests for ShmRingBuffer, ShmRecordRing, and @realtime AudioRing Span APIs."""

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

ZERO_ALLOC_RING_CHECK = """\
import Library.Core.Bytes;
import Library.Core.Time.Timer;
import Library.Media.Realtime.AudioRing;
import Library.Media.Realtime.RealtimeWorkerPool;
import Library.System.IPC;

uint copyThroughAudioRing(AudioRing ring, Span<const float> src, Span<float> dst, uint frames) {
    uint wrote = ring.writeSpan(src, frames);
    if (wrote == 0u) { return 0u; }
    return ring.readSpan(dst, wrote);
}

@realtime
uint realtimeCopyThroughRawStorage(struct AudioRingStorage* storage, Span<const float> src, Span<float> dst, uint frames) {
    uint wrote = AudioRings.writeSpan(storage, src, frames);
    if (wrote == 0u) { return 0u; }
    return AudioRings.readSpan(storage, dst, wrote);
}

int main() {
    /* 1. ShmRingBuffer: zero-reallocation tryReadInto(Bytes) + tryWriteSpan / tryReadIntoSpan. */
    string ringName = "btrc-za-ring-test";
    ShmRingBuffer.remove(ringName);
    ShmRingBuffer producer = ShmRingBuffer.create(ringName, 65536, SHM_RING_SINGLE_PRODUCER, SHM_RING_PRODUCER);
    ShmRingBuffer? maybeConsumer = ShmRingBuffer.open(ringName, SHM_RING_CONSUMER);
    if (maybeConsumer == null) { producer.close(); ShmRingBuffer.remove(ringName); return 1; }
    ShmRingBuffer consumer = maybeConsumer;

    Bytes reusable = Bytes();
    reusable.reserve(8192);
    int initialCap = reusable.capacity;

    /* Empty polls must not resize or allocate. */
    for (int i = 0; i < 2000; i++) {
        if (consumer.tryReadInto(reusable)) { return 2; }
    }
    if (reusable.capacity != initialCap || reusable.length != 0) { return 3; }

    /* Mixed-size hot loop with zero reallocations. */
    Bytes msgSmall = Bytes.fromString("input-event-0123");
    Bytes msgLarge = Bytes.zeros(2048);
    msgLarge.set(0, 0x5A);
    msgLarge.set(2047, 0xA5);
    Bytes msgEmpty = Bytes();
    for (int i = 0; i < 1000; i++) {
        if (!producer.tryWrite(msgSmall) || !consumer.tryReadInto(reusable)) { return 4; }
        if (reusable.length != msgSmall.length || reusable.get(0) != 105) { return 5; }
        if (!producer.tryWrite(msgLarge) || !consumer.tryReadInto(reusable)) { return 6; }
        if (reusable.length != 2048 || reusable.get(0) != 0x5A || reusable.get(2047) != 0xA5) { return 7; }
        if (!producer.tryWrite(msgEmpty) || !consumer.tryReadInto(reusable)) { return 8; }
        if (reusable.length != 0) { return 9; }
    }
    if (reusable.capacity != initialCap) { return 10; }

    /* Span fast path: tryWriteSpan + tryReadIntoSpan + too-small (-2) retry. */
    unsigned char txBuf[128];
    for (int i = 0; i < 128; i++) { txBuf[i] = (unsigned char)((i * 7 + 3) & 0xFF); }
    unsigned char smallRx[16];
    unsigned char rxBuf[256];
    if (consumer.tryReadIntoSpan(Span(rxBuf)) != -1) { return 11; }
    if (!producer.tryWriteSpan(Span(txBuf))) { return 12; }
    if (consumer.tryReadIntoSpan(Span(smallRx)) != -2) { return 13; }
    if (consumer.lastMessageLength() != 128) { return 14; }
    int gotBytes = consumer.tryReadIntoSpan(Span(rxBuf));
    if (gotBytes != 128 || rxBuf[0] != txBuf[0] || rxBuf[127] != txBuf[127]) { return 15; }

    /* Blocking readInto(Bytes) across threads preserves capacity. */
    Thread<bool> sender = spawn(() => {
        Timer.sleepMillis(10);
        return producer.tryWrite(Bytes.fromString("wake-payload"));
    });
    var rStatus = consumer.readInto(reusable, 2000);
    bool sentOk = sender.join();
    if (!sentOk || rStatus != SHM_RING_OK || reusable.toStringLossy() != "wake-payload" || reusable.capacity != initialCap) { return 16; }

    producer.close();
    consumer.close();
    ShmRingBuffer.remove(ringName);

    /* 2. ShmRecordRing: zero-allocation tryWriteSpan / tryReadIntoSpan. */
    var recConsumer = ShmRecordRing.create(64, 128, SHM_RING_SINGLE_PRODUCER, true);
    var recProducer = ShmRecordRing.openProducer(recConsumer.region(), recConsumer.producerDoorbell());
    unsigned char recTx[64];
    unsigned char recRx[64];
    unsigned char recTooSmall[32];
    for (int i = 0; i < 64; i++) { recTx[i] = (unsigned char)(i + 11); }
    if (recConsumer.tryReadIntoSpan(Span(recRx)) != 0) { return 17; }
    if (recConsumer.tryReadIntoSpan(Span(recTooSmall)) != -1) { return 18; }
    for (int iter = 0; iter < 2000; iter++) {
        recTx[0] = (unsigned char)(iter & 0xFF);
        if (!recProducer.tryWriteSpan(Span(recTx))) { return 19; }
        if (recConsumer.tryReadIntoSpan(Span(recRx)) != 64) { return 20; }
        if (recRx[0] != recTx[0] || recRx[63] != recTx[63]) { return 21; }
    }
    recProducer.close();
    recConsumer.close();

    /* 3. @realtime AudioRing / AudioRings Span<float> API across >512-sample chunk boundary. */
    AudioRing audioRing = AudioRing(2u, 1024u);
    float inStereo[1200]; /* 600 stereo frames > 512-sample internal staging chunk */
    float outStereo[1200];
    for (int i = 0; i < 1200; i++) {
        inStereo[i] = (float)(i - 600) * 0.001f;
        outStereo[i] = 0.0f;
    }
    uint moved1 = copyThroughAudioRing(audioRing, Span(inStereo), Span(outStereo), 600u);
    if (moved1 != 600u || outStereo[0] != inStereo[0] || outStereo[1199] != inStereo[1199]) { return 22; }
    for (int i = 0; i < 1200; i++) { outStereo[i] = 0.0f; }
    uint moved2 = realtimeCopyThroughRawStorage(audioRing.storage(), Span(inStereo), Span(outStereo), 600u);
    if (moved2 != 600u || outStereo[511] != inStereo[511] || outStereo[1199] != inStereo[1199]) { return 23; }
    audioRing.close();

    /* 4. RealtimeWorkerPool lifecycle smoke check. */
    var pool = RealtimeWorkerPool(1, 2666667LL);
    pool.joinNewWorkInterval();
    pool.leaveWorkgroup();
    if (!pool.waitIdle(1000)) { pool.close(); return 24; }
    pool.close();

    print("PASS: ShmRingBuffer, ShmRecordRing, and AudioRing zero-alloc Span paths");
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


def _clang_path() -> str | None:
    if sys.platform == "darwin" and Path("/usr/bin/clang").is_file():
        return "/usr/bin/clang"
    return shutil.which("clang")


@pytest.mark.parametrize("sanitize", [False, True])
def test_shm_and_audio_ring_zero_alloc_paths(tmp_path: Path, sanitize: bool) -> None:
    cc = _clang_path()
    if not cc:
        pytest.skip("clang unavailable")
    source = tmp_path / "ZeroAllocRingCheck.btrc"
    source.write_text(ZERO_ALLOC_RING_CHECK, encoding="utf-8")
    c_path = tmp_path / "ZeroAllocRingCheck.c"
    res, plan_path = _transpile(source, c_path, _host_target())
    assert res.returncode == 0, res.stderr

    executable = tmp_path / "ZeroAllocRingCheck"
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
    assert ran.stdout == "PASS: ShmRingBuffer, ShmRecordRing, and AudioRing zero-alloc Span paths\n"
    assert ran.stderr == ""


def test_shm_and_audio_ring_build_for_windows(tmp_path: Path) -> None:
    if not shutil.which("zig"):
        pytest.skip("zig unavailable for Windows build")
    source = tmp_path / "ZeroAllocRingWin.btrc"
    source.write_text(ZERO_ALLOC_RING_CHECK, encoding="utf-8")
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    with TargetEnvironment(windows_row, TargetToolchain(windows_row), tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, tmp_path / "ZeroAllocRingWin.c", "windows-x86_64")
        assert res.returncode == 0, res.stderr
        output = tmp_path / "ZeroAllocRingWin.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=tmp_path / "ZeroAllocRingWin.c",
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()
