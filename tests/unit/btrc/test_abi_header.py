"""A protocol has one btrc owner. Each native peer checks its own C11 layout."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python import Compiler, CompilerOptions
from tests.harness.toolchains import C_COMPILE_TIMEOUT, HOST_C_COMPILERS, TRANSPILE_TIMEOUT

ROOT = Path(__file__).resolve().parents[3]
PROTOCOL = ROOT / "src/stdlib/Media/Realtime/AudioPipelineProtocol.btrc"


def _emit(command, source, output, *args):
    return subprocess.run(
        [*command, "--emit-abi-header", *args, str(source), "-o", str(output)],
        cwd=ROOT,
        env={**os.environ, "BTRC_HOME": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=TRANSPILE_TIMEOUT,
    )


def test_audio_protocol_matches_frozen_worker_layout(tmp_path, immutable_btrcc):
    atomics = ("AudioPipelineAtomic32", "AudioPipelineAtomic64")
    aliases = (
        "AUDIO_PIPELINE_*=BTRDAW_SHM_*",
        "AudioPipelineMidiEvent=BtrdawShmMidiEvent",
        "AudioPipelineControl=BtrdawShmControl",
        "AudioPipelineLatest=BtrdawShmLatest",
        "AudioPipelinePoint=BtrdawShmPoint",
        "AudioPipelineSlot=BtrdawShmPipeSlot",
        "AudioPipelineMapping=BtrdawShmAudioBlock",
    )
    options = CompilerOptions(abi_header=True, abi_atomics=atomics, abi_aliases=aliases)
    result = Compiler().compile(PROTOCOL.read_text(), str(PROTOCOL), options)
    assert result.successful, (result.failure, result.diagnostics)
    assert not result.native_plan.as_dict()["packages"]
    assert result.ir_module is None
    header = result.c_source
    assert "#define BTRDAW_SHM_VERSION 5u\n" in header
    assert "BtrdawShmPoint points[BTRDAW_SHM_POINTS];" in header
    assert "typedef _Atomic(uint64_t) AudioPipelineAtomic64;" in header
    assert "AudioPipelineAtomic32 reqSeq;" in header
    assert "ATOMIC_LONG_LOCK_FREE" in header and "ATOMIC_LLONG_LOCK_FREE" in header
    assert "sizeof(BtrdawShmPipeSlot) == 329776" in header
    assert "offsetof(BtrdawShmAudioBlock, pipeSlots) == 102672" in header
    assert "sizeof(BtrdawShmAudioBlock) == 762224" in header
    flags = [word for name in atomics for word in ("--abi-atomic", name)]
    flags.extend(word for rule in aliases for word in ("--abi-alias", rule))
    path = tmp_path / "Worker.h"
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        path.unlink(missing_ok=True)
        built = _emit(command, PROTOCOL, path, *flags)
        assert built.returncode == 0, built.stderr
        assert path.read_bytes() == header.encode()
    for cc in HOST_C_COMPILERS:
        syntax = [cc, "-x", "c", "-std=c11", "-pedantic-errors", "-fsyntax-only", str(path)]
        subprocess.run(syntax, timeout=C_COMPILE_TIMEOUT, check=True)
        packed = subprocess.run([*syntax, "-fpack-struct=1"], capture_output=True, timeout=C_COMPILE_TIMEOUT)
        assert packed.returncode != 0


def test_abi_header_recomputes_dependent_layout_without_reading_workspace(tmp_path, immutable_btrcc):
    (tmp_path / "btrc.toml").write_text("broken [\n")
    source, header = tmp_path / "Wire.btrc", tmp_path / "Wire.h"
    for width, offset in ((3, 12), (4, 16), (3, 12)):
        source.write_text(
            f"const int WIDTH = {width};\n"
            "struct Word { uint32_t bits; };\n"
            "struct Wire { struct Word words[WIDTH]; uint32_t end; };\n"
        )
        reference = Compiler().compile(source.read_text(), str(source), CompilerOptions(abi_header=True))
        assert reference.successful, reference.failure
        run = _emit([str(immutable_btrcc)], source, header)
        assert run.returncode == 0, run.stderr
        assert header.read_bytes() == reference.c_source.encode()
        assert f"offsetof(Wire, end) == {offset}" in reference.c_source
    assert not (tmp_path / "btrc.lock").exists()


@pytest.mark.parametrize(
    "source_text,flags,diagnostic",
    [
        ("import Library.Core.Math;", (), "--emit-abi-header requires one source without imports or native providers"),
        ("struct Wire { char* name; };", (), "ABI field 'Wire.name' needs a fixed-width scalar or earlier record"),
        ("typedef float F;", ("--abi-atomic", "F"), "--abi-atomic requires a uint32_t or uint64_t typedef, got 'F'"),
        ("typedef uint32_t U;", ("--abi-atomic", "V"), "unknown or duplicate --abi-atomic typedef 'V'"),
        ("typedef uint32_t U;", ("--abi-alias", "U=BAD;"), "invalid --abi-alias 'U=BAD;'"),
        ("typedef uint32_t U;", ("--abi-alias", "V=W"), "unmatched or overlapping --abi-alias 'V=W'"),
        ("typedef uint32_t U; typedef uint64_t V;", ("--abi-alias", "U=V"), "invalid or duplicate ABI name 'V'"),
    ],
)
def test_abi_header_refuses_nonportable_or_stale_projections(tmp_path, immutable_btrcc, source_text, flags, diagnostic):
    source, header = tmp_path / "Invalid.btrc", tmp_path / "Out.h"
    source.write_text(source_text + "\n")
    for command in ([sys.executable, "-m", "src.compiler.python.main"], [str(immutable_btrcc)]):
        run = _emit(command, source, header, *flags)
        assert run.returncode != 0
        assert run.stderr.strip() == f"error: {diagnostic}"
        assert not header.exists()
