"""Persistent duplex MCP SessionTransport, server push, and strict expectRevision validation."""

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
RUN_TIMEOUT = 60

MCP_SESSION_CHECK = """\
import Library.Core.Commands;
import Library.Core.Commands.Arguments;
import Library.Core.Commands.Command;
import Library.Core.Commands.CommandChannel;
import Library.Core.Commands.UndoHistory;
import Library.Core.Data.JSON;
import Library.Interop.MCP.JSONRPC;
import Library.Interop.MCP.MCPServer;
import Library.Interop.MCP.SessionTransport;
import Library.System.FileSystem;

class Counter {
    public int value = 0;
    public Counter() {}
}

class AddEdit implements IEdit {
    private Counter _counter;
    private int _delta;
    public AddEdit(Counter counter, int delta) {
        self._counter = counter;
        self._delta = delta;
    }
    public void undo() { self._counter.value -= self._delta; }
    public void redo() { self._counter.value += self._delta; }
    public long long sizeBytes() { return 16LL; }
    public bool merge(IEdit later) { return false; }
}

class AddCommand implements ICommand {
    private Counter _counter;
    public AddCommand(Counter counter) { self._counter = counter; }
    public CommandAvailability availability(CommandArguments? args) { return CommandAvailability.enabled(); }
    public CommandResult perform(CommandArguments args, CommandContext context) {
        int delta = (int)args.integer("delta");
        self._counter.value += delta;
        return CommandResult.done(AddEdit(self._counter, delta), JSONValue.makeInt(self._counter.value));
    }
}

class ReadQuery implements IQuery {
    private Counter _counter;
    public ReadQuery(Counter counter) { self._counter = counter; }
    public JSONValue read(CommandArguments args) { return JSONValue.makeInt(self._counter.value); }
}

@ui
bool pollServerOnUiThread(MCPSessionServer server) {
    return server.poll();
}

int main() {
    var counter = Counter();
    var commands = Commands();
    commands.registry.add(CommandSpec.edit("counter.add", "Add").argument(ArgumentSpec.integer("delta")), AddCommand(counter));
    commands.registry.addQuery(CommandSpec.query("counter.get", "Get"), ReadQuery(counter));

    var mcp = MCPServer(commands, "session-test", "1.0");
    mcp.listChanged = true;

    /* 1. Strict expectRevision validation in MCPServer and CommandChannel. */
    var negReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(10), "tools/call", JSONValue.parse("{\\"name\\": \\"counter.add\\", \\"arguments\\": {\\"delta\\": 5, \\"expectRevision\\": -1}}")));
    if (negReply == null || !negReply.has("error") || negReply.get("error").get("code").asInt() != -32602) { return 1; }
    var fracReply = mcp.handle(JSONRPC.request(JSONValue.makeInt(11), "tools/call", JSONValue.parse("{\\"name\\": \\"counter.add\\", \\"arguments\\": {\\"delta\\": 5, \\"expectRevision\\": 0.5}}")));
    if (fracReply == null || !fracReply.has("error") || fracReply.get("error").get("code").asInt() != -32602) { return 2; }
    if (counter.value != 0) { return 3; }

    var channel = CommandChannel(commands);
    var chNeg = channel.answer("command", JSONValue.parse("{\\"name\\": \\"counter.add\\", \\"arguments\\": {\\"delta\\": 5}, \\"expectRevision\\": -1}"));
    if (chNeg == null || !chNeg.has("error")) { return 4; }
    var chFrac = channel.answer("undo", JSONValue.parse("{\\"expectRevision\\": 1.5}"));
    if (chFrac == null || !chFrac.has("error")) { return 5; }
    var chBadType = channel.answer("command", JSONValue.parse("{\\"name\\": \\"counter.add\\", \\"arguments\\": {\\"delta\\": 5}, \\"expectRevision\\": \\"0\\"}"));
    if (chBadType == null || !chBadType.has("error")) { return 6; }
    if (counter.value != 0) { return 7; }

    /* 2. Persistent duplex MCPSessionServer + MCPSessionClient round-trip with undo/redo and server push. */
    string dir = FileSystem.tempDir("mcps-");
    string sock = f"{dir}/s.sock";
    MCPSessionServer? opened = MCPSessionServer.open(mcp, sock);
    if (opened == null) {
        FileSystem.removeRecursive(dir);
        return 8;
    }
    MCPSessionServer server = opened;
    if (pollServerOnUiThread(server)) {
        server.close();
        FileSystem.removeRecursive(dir);
        return 12;
    }

    Thread<int> clientThread = spawn(() => {
        MCPSessionClient? connected = MCPSessionClient.connect(sock, 5000);
        if (connected == null) { return 101; }
        MCPSessionClient client = connected;

        var init = client.call(JSONRPC.request(JSONValue.makeInt(1), "initialize", JSONValue.parse("{\\"protocolVersion\\": \\"2025-11-25\\"}")), 5000);
        if (!init.has("result") || !init.get("result").get("capabilities").get("tools").get("listChanged").asBool()) { client.close(); return 102; }

        /* Notification returns null without waiting for a reply. */
        var note = client.call(JSONRPC.notification("notifications/initialized"), 5000);
        if (!note.isNull()) { client.close(); return 103; }

        /* Edit -> Undo -> Redo -> Stale check all over ONE persistent connection. */
        var added = client.call(JSONRPC.request(JSONValue.makeInt(2), "tools/call", JSONValue.parse("{\\"name\\": \\"counter.add\\", \\"arguments\\": {\\"delta\\": 7, \\"expectRevision\\": 0}}")), 5000);
        if (!added.has("result") || added.get("result").get("structuredContent").get("result").asInt() != 7) { client.close(); return 104; }

        var undone = client.call(JSONRPC.request(JSONValue.makeInt(3), "tools/call", JSONValue.parse("{\\"name\\": \\"history.undo\\", \\"arguments\\": {\\"expectRevision\\": 1}}")), 5000);
        if (!undone.has("result") || undone.get("result").get("isError").asBool()) { client.close(); return 105; }

        var read0 = client.call(JSONRPC.request(JSONValue.makeInt(4), "tools/call", JSONValue.parse("{\\"name\\": \\"counter.get\\", \\"arguments\\": {}}")), 5000);
        if (!read0.has("result") || read0.get("result").get("structuredContent").get("result").asInt() != 0) { client.close(); return 106; }

        var redone = client.call(JSONRPC.request(JSONValue.makeInt(5), "tools/call", JSONValue.parse("{\\"name\\": \\"history.redo\\", \\"arguments\\": {\\"expectRevision\\": 2}}")), 5000);
        if (!redone.has("result") || redone.get("result").get("isError").asBool()) { client.close(); return 107; }

        /* Server push: receive notifications/tools/list_changed. */
        var pushed = client.nextNotification(5000);
        if (pushed == null || !pushed.has("method") || pushed.get("method").asString() != "notifications/tools/list_changed") { client.close(); return 108; }

        client.close();
        return 0;
    });

    /* Handle initialize + initialized notification + 4 tool calls = 6 messages. */
    int handled = 0;
    int turns = 0;
    while (handled < 6 && turns < 200) {
        if (server.serveOnce(200)) { handled++; }
        turns++;
    }
    int pushedCount = server.notifyToolsChanged();
    int clientCode = clientThread.join();
    server.close();
    FileSystem.removeRecursive(dir);

    if (handled != 6) { return 9; }
    if (pushedCount != 1) { return 10; }
    if (clientCode != 0) { return clientCode; }
    if (counter.value != 7) { return 11; }
    print("PASS: mcp session transport and expectRevision");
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


@pytest.mark.parametrize("c_compiler,sanitized", [("gcc", False), ("clang", False), ("clang", True)])
def test_mcp_session_transport_and_revision_validation(c_compiler: str, sanitized: bool, tmp_path: Path) -> None:
    if sys.platform not in ("linux", "darwin"):
        pytest.skip("POSIX host test")
    if not shutil.which(c_compiler):
        pytest.skip(f"{c_compiler} is unavailable")
    if sanitized and sys.platform == "darwin":
        c_compiler = "/usr/bin/clang"
    source = tmp_path / "MCPSessionCheck.btrc"
    source.write_text(MCP_SESSION_CHECK, encoding="utf-8")
    target = PackageTarget.parse(None)
    target_text = f"{target.operating_system}-{target.architecture}"
    generated = tmp_path / "MCPSessionCheck.c"
    res, plan_path = _transpile(source, generated, target_text)
    assert res.returncode == 0, res.stderr
    executable = tmp_path / "MCPSessionCheck"
    compile_flags = ["-Wall", "-Wextra", "-Werror", "-pedantic-errors"]
    link_flags: list[str] = []
    if sanitized:
        compile_flags += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
        link_flags += ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
    saved_env = dict(os.environ)
    try:
        if sanitized and sys.platform == "darwin":
            os.environ.pop("DEVELOPER_DIR", None)
            os.environ.pop("SDKROOT", None)
            compile_flags += ["-isysroot", saved_env["BTRC_NATIVE_SYSROOT"], "-target", saved_env["BTRC_NATIVE_TARGET"]]
            link_flags += ["-isysroot", saved_env["BTRC_NATIVE_SYSROOT"], "-target", saved_env["BTRC_NATIVE_TARGET"]]
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=generated,
            output=executable,
            cc=c_compiler,
            optimization=1,
            compile_flags=compile_flags,
            link_flags=link_flags,
        )
    finally:
        os.environ.clear()
        os.environ.update(saved_env)
    ran = subprocess.run([str(executable)], capture_output=True, text=True, timeout=RUN_TIMEOUT)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert ran.stdout == "PASS: mcp session transport and expectRevision\n"


def test_mcp_session_transport_builds_for_windows(tmp_path: Path) -> None:
    source = tmp_path / "WinMCPSession.btrc"
    source.write_text(
        """\
import Library.Core.Commands;
import Library.Interop.MCP.MCPServer;
import Library.Interop.MCP.SessionTransport;

int main() {
    var server = MCPServer(Commands(), "win-mcp", "1.0");
    server.listChanged = true;
    MCPSessionServer? opened = MCPSessionServer.open(server, "C:\\\\Temp\\\\nonexistent\\\\mcp.sock");
    if (opened != null) { opened.close(); }
    return 0;
}
""",
        encoding="utf-8",
    )
    generated = tmp_path / "WinMCPSession.c"
    windows_row = next(row for row in TARGET_ROWS if row.label == "windows-x86_64")
    toolchain = TargetToolchain(windows_row)
    with TargetEnvironment(windows_row, toolchain, tmp_path / "win-target").applied():
        res, plan_path = _transpile(source, generated, "windows-x86_64")
        assert res.returncode == 0, res.stderr
        if not shutil.which("zig"):
            pytest.skip("zig unavailable for Windows build")
        output = tmp_path / "WinMCPSession.exe"
        NativePlanBuilder().build(
            plan_path=plan_path,
            generated_c=generated,
            output=output,
            cc=["zig", "cc", "-target", "x86_64-windows-gnu"],
        )
        assert output.is_file()
