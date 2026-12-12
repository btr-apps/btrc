"""Rejected frame packets must release every fd installed by recvmsg."""

import ctypes
import os
import socket
import struct
import subprocess
import sys
from array import array
from pathlib import Path

import pytest

from tests.harness.toolchains import C_COMPILE_TIMEOUT


@pytest.mark.skipif(sys.platform != "linux", reason="Linux DMA-BUF socket")
def test_discard_malformed_dma_bufs_without_leaking_fds(tmp_path):
    root = Path(__file__).resolve().parents[3]
    source = root / "src/stdlib/UI/Native/Linux/DmaBufReceiver.c"
    fence = root / "tests/native/gui/linux/DmaBufFence.c"
    so = tmp_path / "receiver.so"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-pedantic-errors",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fPIC",
            "-shared",
            f"-I{source.parent}",
            source,
            fence,
            "-Wl,--wrap=ioctl",
            "-o",
            so,
        ],
        check=True,
        timeout=C_COMPILE_TIMEOUT,
    )
    receiver = ctypes.CDLL(str(so))
    receiver.btrcDmaBufListen.argtypes = [ctypes.c_int]
    receiver.btrcDmaBufListen.restype = ctypes.c_void_p
    receiver.btrcDmaBufAddress.argtypes = [ctypes.c_void_p]
    receiver.btrcDmaBufAddress.restype = ctypes.c_char_p
    receiver.btrcDmaBufReceive.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    receiver.btrcDmaBufReceive.restype = ctypes.c_bool
    receiver.btrcDmaBufDisconnect.argtypes = [ctypes.c_void_p]
    receiver.btrcDmaBufDisconnect.restype = None
    receiver.btrcDmaBufRelease.argtypes = [ctypes.c_void_p]
    receiver.btrcDmaBufRelease.restype = None
    receiver.frameSize.restype = ctypes.c_size_t
    receiver.enableTestFence.restype = None

    endpoint = receiver.btrcDmaBufListen(os.getpid())
    assert endpoint
    try:
        address = receiver.btrcDmaBufAddress(endpoint)
        header = struct.pack("<4sIIIQII8I", b"BTF1", 16, 16, 0x34325258, 0, 1, 0, 64, *([0] * 7))
        frame = ctypes.create_string_buffer(receiver.frameSize())
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sender, (tmp_path / "regular").open("w+b") as file:
            file.truncate(4096)
            initial = len(os.listdir("/proc/self/fd"))
            for payload, count in [
                (header, 1),
                (header, 0),
                (header, 2),
                (header, 30),
                (header[:-1], 1),
                (header + b"!", 1),
            ]:
                rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [file.fileno()] * count))] if count else []
                sender.sendmsg([payload], rights, 0, address)
                assert not receiver.btrcDmaBufReceive(endpoint, frame)
                assert len(os.listdir("/proc/self/fd")) == initial

            receiver.enableTestFence()
            rights = [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array("i", [file.fileno()]))]

            def packet(*rects, version=b"BTF4", count=None, extension=bytes(32)):
                prefix = version + header[4:28] + struct.pack("<I", len(rects) if count is None else count)
                return prefix + header[32:] + extension + b"".join(struct.pack("<4I", *rect) for rect in rects)

            def accepted(payload, count):
                sender.sendmsg([payload], rights, 0, address)
                assert receiver.btrcDmaBufReceive(endpoint, frame)
                assert struct.unpack_from("=I", frame, 28)[0] == count
                receiver.btrcDmaBufRelease(frame)
                assert len(os.listdir("/proc/self/fd")) == initial

            edge = (15, 15, 1, 1)
            accepted(header, 0)
            accepted(packet(*[(x, x, 1, 1) for x in range(16)]), 16)
            for invalid in [
                packet(edge, version=b"BTF2", extension=b""),
                packet(edge, version=b"BTF3"),
                packet(edge, extension=b""),
                packet(edge, extension=struct.pack("<8I", 0, 0, 1, 0, 1, 0, 0, 0)),
                packet(edge, extension=struct.pack("<8I", 2, 0, 0, 0, 0, 0, 0, 0)),
                packet(edge, version=b"BTF1"),
                packet(),
                packet(edge, count=2),
                packet(edge, count=0xFFFFFFFF),
                packet(*([edge] * 17)),
                packet(edge) + b"!",
                packet(edge)[:-1],
                packet((0, 0, 0, 1)),
                packet((0, 0, 1, 0)),
                packet((16, 0, 1, 1)),
                packet((0, 16, 1, 1)),
                packet(edge, (15, 0, 2, 1)),
                packet((0, 15, 1, 2)),
                packet((1, 1, 0xFFFFFFFF, 1)),
                packet((1, 1, 1, 0xFFFFFFFF)),
            ]:
                sender.sendmsg([invalid], rights, 0, address)
                assert not receiver.btrcDmaBufReceive(endpoint, frame)
                assert len(os.listdir("/proc/self/fd")) == initial
                accepted(packet(edge), 0)  # A rejected image breaks the producer's chain.
                accepted(packet(edge), 1)
            for _ in range(120):
                accepted(packet(edge, edge), 2)
            accepted(header, 0)
    finally:
        receiver.btrcDmaBufDisconnect(endpoint)
    assert not Path(os.fsdecode(address)).parent.exists()
