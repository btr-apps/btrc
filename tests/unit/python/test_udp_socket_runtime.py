"""Library.Net.Sockets.UDPSocket and DNSResolver runtime, nonblocking, and cross-target contracts (btrc#285, #346)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from src.compiler.python.abi.generated import TARGET_ROWS
from src.compiler.python.frontend.packages import PackageTarget
from src.runtime.link_plan.native_plan import NativePlanBuilder, NativePlanReader, TargetToolchain
from tests.harness.runner import TargetEnvironment

ROOT = Path(__file__).resolve().parents[3]
COMPILE_TIMEOUT = 240
RUN_TIMEOUT = 60

UDP_CONFORMANCE = """\
import Library.Core.Bytes;
import Library.Core.Collections.Vector;
import Library.Net.Sockets;

int main() {
    if (IPv4Address.broadcast().number() != 0xFFFFFFFFLL) { return 1; }
    if (IPv4Address.broadcast().toString() != "255.255.255.255") { return 2; }

    bool badPortThrew = false;
    try { UDPSocket.bind(IPv4Address.loopback(), 70000); } catch (string err) { badPortThrew = err.contains("65535"); }
    if (!badPortThrew) { return 3; }

    UDPSocket receiver = UDPSocket.bind(IPv4Address.loopback(), 0);
    if (!receiver.isOpen() || receiver.port() <= 0 || receiver.handle() < 0) { return 4; }

    /* Nonblocking poll on empty socket returns null / false cleanly. */
    if (receiver.recvFrom(64, 0) != null) { return 5; }
    UDPDatagram reusable = UDPDatagram.empty();
    if (receiver.recvFromInto(reusable, 64, 15)) { return 6; }

    UDPSocket sender = UDPSocket.open();
    if (!sender.isOpen() || sender.port() <= 0) { return 7; }
    if (!sender.setBroadcast(true)) { return 8; }
    if (!sender.setBroadcast(false)) { return 9; }
    if (!sender.setBroadcast(true)) { return 10; }

    /* 102-byte Wake-on-LAN style payload over loopback. */
    Bytes wol = Bytes();
    for (int i = 0; i < 6; i++) { wol.append(0xFF); }
    for (int rep = 0; rep < 16; rep++) {
        wol.append(0xAA);
        wol.append(0xBB);
        wol.append(0xCC);
        wol.append(0xDD);
        wol.append(0xEE);
        wol.append(0x01);
    }
    if (wol.length != 102) { return 11; }

    int sent = sender.sendTo(IPv4Address.loopback(), receiver.port(), wol, 1000);
    if (sent != 102) { return 12; }

    UDPDatagram? got = receiver.recvFrom(256, 1000);
    if (got == null) { return 13; }
    if (got.data.length != 102) { return 14; }
    if (!got.address.equals(IPv4Address.loopback())) { return 15; }
    if (got.port != sender.port()) { return 16; }
    for (int i = 0; i < 6; i++) {
        if (got.data.get(i) != 0xFF) { return 17; }
    }
    if (got.data.get(6) != 0xAA || got.data.get(101) != 0x01) { return 18; }

    /* Zero-allocation reuse via recvFromInto across multiple datagrams, including empty payload. */
    Bytes second = Bytes.fromString("second-packet");
    if (sender.sendTo(IPv4Address.loopback(), receiver.port(), second, 1000) != second.length) { return 19; }
    if (!receiver.recvFromInto(reusable, 256, 1000)) { return 20; }
    if (reusable.data.toString() != "second-packet" || reusable.port != sender.port()) { return 21; }

    Bytes empty = Bytes();
    if (sender.sendTo(IPv4Address.loopback(), receiver.port(), empty, 1000) != 0) { return 22; }
    if (!receiver.recvFromInto(reusable, 256, 1000)) { return 23; }
    if (reusable.data.length != 0 || !reusable.address.equals(IPv4Address.loopback())) { return 24; }

    /* Bidirectional reply back to sender. */
    if (receiver.sendTo(reusable.address, reusable.port, Bytes.fromString("ack"), 1000) != 3) { return 25; }
    UDPDatagram? reply = sender.recvFrom(64, 1000);
    if (reply == null || reply.data.toString() != "ack" || reply.port != receiver.port()) { return 26; }

    /* Invalid port rejected cleanly without crashing. */
    if (sender.sendTo(IPv4Address.loopback(), 0, second, 100) != -1) { return 27; }

    /* Nonblocking trySendTo / trySendSliceTo / tryRecvFromInto (btrc#346). */
    UDPDatagram nb = UDPDatagram(Bytes.fromString("keep"), IPv4Address.any(), 77);
    if (receiver.tryRecvFromInto(nb, 256) != UDP_SOCKET_WOULD_BLOCK) { return 32; }
    if (nb.data.toString() != "keep" || nb.port != 77) { return 33; }

    Bytes frame = Bytes.fromString("HDR:hello-nat:TRL");
    if (sender.trySendSliceTo(IPv4Address.loopback(), receiver.port(), frame, 4, 9) != 9) { return 34; }
    int gotNb = UDP_SOCKET_WOULD_BLOCK;
    for (int attempt = 0; attempt < 1000 && gotNb == UDP_SOCKET_WOULD_BLOCK; attempt++) {
        gotNb = receiver.tryRecvFromInto(nb, 256);
    }
    if (gotNb != 9 || nb.data.toString() != "hello-nat" || !nb.address.equals(IPv4Address.loopback()) || nb.port != sender.port()) { return 35; }

    /* Zero-byte datagram returns 0, distinct from UDP_SOCKET_WOULD_BLOCK (-1). */
    if (sender.trySendSliceTo(IPv4Address.loopback(), receiver.port(), frame, 4, 0) != 0) { return 36; }
    int gotZero = UDP_SOCKET_WOULD_BLOCK;
    for (int attempt = 0; attempt < 1000 && gotZero == UDP_SOCKET_WOULD_BLOCK; attempt++) {
        gotZero = receiver.tryRecvFromInto(nb, 256);
    }
    if (gotZero != 0 || nb.data.length != 0 || !nb.address.equals(IPv4Address.loopback()) || nb.port != sender.port()) { return 37; }

    /* Out-of-bounds slice and invalid port return UDP_SOCKET_FAILED (-2). */
    if (sender.trySendSliceTo(IPv4Address.loopback(), receiver.port(), frame, -1, 4) != UDP_SOCKET_FAILED) { return 38; }
    if (sender.trySendSliceTo(IPv4Address.loopback(), receiver.port(), frame, 15, 5) != UDP_SOCKET_FAILED) { return 39; }
    if (sender.trySendTo(IPv4Address.loopback(), 0, second) != UDP_SOCKET_FAILED) { return 40; }

    /* Host DNS resolution: dotted literal fast path, localhost lookup, and negative cases (btrc#346). */
    IPv4Address? literal = DNSResolver.resolveIPv4("127.0.0.2");
    if (literal == null || literal.toString() != "127.0.0.2") { return 41; }
    Vector<IPv4Address> literalAll = DNSResolver.resolveAllIPv4("10.0.2.3");
    if (literalAll.length != 1 || literalAll.get(0).toString() != "10.0.2.3") { return 42; }

    IPv4Address? local = DNSResolver.resolveIPv4("localhost");
    if (local == null || !local.isLoopback()) { return 43; }
    Vector<IPv4Address> localAll = DNSResolver.resolveAllIPv4("localhost");
    if (localAll.length == 0) { return 44; }
    bool sawLoopback = false;
    for (int i = 0; i < localAll.length; i++) {
        if (localAll.get(i).isLoopback()) { sawLoopback = true; }
        for (int j = i + 1; j < localAll.length; j++) {
            if (localAll.get(i).equals(localAll.get(j))) { return 45; }
        }
    }
    if (!sawLoopback) { return 46; }

    if (DNSResolver.resolveIPv4("") != null) { return 47; }
    if (DNSResolver.resolveAllIPv4("").length != 0) { return 48; }
    if (DNSResolver.resolveIPv4("no such host.invalid") != null) { return 49; }
    if (DNSResolver.resolveAllIPv4("no such host.invalid").length != 0) { return 50; }

    /* Close idempotency and post-close behavior. */
    sender.close();
    sender.close();
    if (sender.isOpen() || sender.port() != -1 || sender.handle() != -1) { return 28; }
    if (sender.setBroadcast(true)) { return 29; }
    if (sender.sendTo(IPv4Address.loopback(), receiver.port(), second, 100) != -1) { return 30; }
    if (sender.recvFrom(64, 0) != null) { return 31; }
    if (sender.trySendTo(IPv4Address.loopback(), receiver.port(), second) != UDP_SOCKET_FAILED) { return 51; }
    if (sender.tryRecvFromInto(nb, 64) != UDP_SOCKET_FAILED) { return 52; }

    receiver.close();
    print("PASS: udp socket conformance");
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


def _compile_strict(c_compiler: str, generated: Path, executable: Path, *, sanitized: bool = False) -> None:
    env = dict(os.environ)
    plan = NativePlanReader().read(generated.with_suffix(".json"))
    assert plan.units == ()
    definitions = [f"-D{name}={value}" if value else f"-D{name}" for name, value in plan.defines]
    sanitizer_flags = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"] if sanitized else []
    sdk_flags = []
    if sanitized and sys.platform == "darwin":
        env.pop("DEVELOPER_DIR", None)
        env.pop("SDKROOT", None)
        sdk_flags = ["-isysroot", env["BTRC_NATIVE_SYSROOT"], "-target", env["BTRC_NATIVE_TARGET"]]
    result = subprocess.run(
        [
            c_compiler,
            *definitions,
            *sanitizer_flags,
            *sdk_flags,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic-errors",
            str(generated),
            "-o",
            str(executable),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_udp_socket_conformance(c_compiler: str, sanitized: bool, tmp_path: Path) -> None:
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("POSIX host conformance test")
    if not shutil.which(c_compiler):
        pytest.skip(f"{c_compiler} is unavailable")
    if sanitized and sys.platform == "darwin":
        c_compiler = "/usr/bin/clang"
    source = tmp_path / "UDPConformance.btrc"
    source.write_text(UDP_CONFORMANCE, encoding="utf-8")
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    generated = tmp_path / "UDPConformance.c"
    res, _plan = _transpile(source, generated, target_text)
    assert res.returncode == 0, res.stderr
    assert res.stderr == "", res.stderr
    executable = tmp_path / "UDPConformance"
    _compile_strict(c_compiler, generated, executable, sanitized=sanitized)
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: udp socket conformance\n"
    assert ran.stderr == ""


def test_udp_socket_windows_provider_builds_strict_c11(tmp_path: Path) -> None:
    source = tmp_path / "WinUDP.btrc"
    source.write_text(
        """\
import Library.Core.Bytes;
import Library.Core.Collections.Vector;
import Library.Net.Sockets;

int main() {
    UDPSocket sock = UDPSocket.open();
    bool ok = sock.setBroadcast(true);
    Bytes packet = Bytes.fromString("wol");
    int sent = sock.sendTo(IPv4Address.broadcast(), 9, packet, 100);
    int nbSent = sock.trySendTo(IPv4Address.loopback(), 9, packet);
    int sliceSent = sock.trySendSliceTo(IPv4Address.loopback(), 9, packet, 1, 2);
    UDPDatagram reusable = UDPDatagram.empty();
    int nbRecv = sock.tryRecvFromInto(reusable, 64);
    UDPDatagram? got = sock.recvFrom(64, 0);
    IPv4Address? resolved = DNSResolver.resolveIPv4("localhost");
    Vector<IPv4Address> allResolved = DNSResolver.resolveAllIPv4("localhost");
    sock.close();
    return ok && sent >= -1 && nbSent >= UDP_SOCKET_FAILED && sliceSent >= UDP_SOCKET_FAILED && nbRecv >= UDP_SOCKET_FAILED && got == null && resolved != null && allResolved.length >= 0 ? 0 : 1;
}
""",
        encoding="utf-8",
    )
    generated = tmp_path / "WinUDP.c"
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    toolchain = TargetToolchain(windows_row)
    with TargetEnvironment(windows_row, toolchain, tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, generated, "windows-x86_64")
        assert res.returncode == 0, res.stderr
        plan_text = plan_path.read_text()
        assert "Win32Sockets.c" in plan_text, plan_text
        assert "ws2_32" in plan_text, plan_text
        if not shutil.which("zig"):
            pytest.skip("zig unavailable for Windows strict C11 compilation")
        win32_c = ROOT / "src" / "stdlib" / "Net" / "Sockets" / "Windows" / "Win32Sockets.c"
        compiled = subprocess.run(
            [
                "zig",
                "cc",
                "-target",
                "x86_64-windows-gnu",
                "-std=c11",
                "-pedantic-errors",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-c",
                str(win32_c),
                "-o",
                str(tmp_path / "Win32Sockets.o"),
            ],
            capture_output=True,
            text=True,
            timeout=COMPILE_TIMEOUT,
        )
        assert compiled.returncode == 0, compiled.stderr
        output = tmp_path / "WinUDP.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=generated,
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()


def test_udp_socket_rejects_ui_blocking_call(tmp_path: Path) -> None:
    source = tmp_path / "UiUdpBad.btrc"
    source.write_text(
        """\
import Library.Core.Bytes;
import Library.Net.Sockets;

@ui
void sendOnUiThread(UDPSocket sock) {
    int ignored = sock.sendTo(IPv4Address.broadcast(), 9, Bytes.fromString("x"), 100);
    if (ignored < 0) { return; }
}

int main() { return 0; }
""",
        encoding="utf-8",
    )
    target = PackageTarget.parse(None)
    res, _plan = _transpile(source, tmp_path / "UiUdpBad.c", f"{target.operating_system}-{target.architecture}")
    assert res.returncode != 0
    assert "blocking_io" in res.stderr or "io" in res.stderr, res.stderr


def test_dns_resolver_rejects_ui_blocking_call(tmp_path: Path) -> None:
    source = tmp_path / "UiDnsBad.btrc"
    source.write_text(
        """\
import Library.Net.Sockets;

@ui
void resolveOnUiThread() {
    IPv4Address? ignored = DNSResolver.resolveIPv4("localhost");
    if (ignored == null) { return; }
}

int main() { return 0; }
""",
        encoding="utf-8",
    )
    target = PackageTarget.parse(None)
    res, _plan = _transpile(source, tmp_path / "UiDnsBad.c", f"{target.operating_system}-{target.architecture}")
    assert res.returncode != 0
    assert "blocking_io" in res.stderr or "io" in res.stderr, res.stderr


def test_udp_nonblocking_methods_compile_on_ui(tmp_path: Path) -> None:
    source = tmp_path / "UiUdpNonBlockingOk.btrc"
    source.write_text(
        """\
import Library.Core.Bytes;
import Library.Net.Sockets;

@ui
int pollNonBlocking(UDPSocket sock, UDPDatagram reusable, Bytes payload) {
    int sent = sock.trySendTo(IPv4Address.loopback(), 5353, payload);
    int sliceSent = sock.trySendSliceTo(IPv4Address.loopback(), 5353, payload, 0, payload.length);
    int recvd = sock.tryRecvFromInto(reusable, 2048);
    return sent + sliceSent + recvd;
}

int main() { return 0; }
""",
        encoding="utf-8",
    )
    target = PackageTarget.parse(None)
    res, _plan = _transpile(
        source, tmp_path / "UiUdpNonBlockingOk.c", f"{target.operating_system}-{target.architecture}"
    )
    assert res.returncode == 0, res.stderr
