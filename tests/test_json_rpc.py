"""The messages of JSON-RPC, and how they are found in a stream."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine" / "python"))

from btrc.build import build  # noqa: E402
from manifests import manifest  # noqa: E402

PROGRAM = r"""import Library.Core.Data.{JSON, JSONRPC};
import Library.Net.{RPCReader, Transport};

/// Answers `ping`, and has nothing else.
string? answer(string message) {
	try {
		RPCRequest request = RPCRequest.parse(message);
		JSONValue? id = request.id;
		if (id == null) {
			return null;
		}
		if (request.method == "ping") {
			return JSONRPC.result(id, JSONValue.Object(request.parameters));
		}
		return JSONRPC.error(id, RPCError.UnknownMethod, "no such method", JSONValue.Int(5));
	} catch (RPCFailure failure) {
		return JSONRPC.error(failure.id || JSONValue.Null, failure.number, "refused");
	}
}

/// What a stream with these bytes gets as answers, or why it ended.
void talk(string text) {
	MemoryTransport stream = MemoryTransport.create();
	try {
		stream.injectIncoming(text.toBytes());
		stream.setMaxReadChunk(7);
		i64 count = RPCReader.serve(stream, answer);
		Console.print(JSON.stringify(JSONValue.Array([JSONValue.Int(count), JSONValue.Text(string.fromBytes(stream.drainOutgoing()))])));
	} catch (FormatError error) {
		Console.print(JSON.stringify(JSONValue.Text(error.message())));
	} finally {
		stream.close();
	}
}

void main() {
	string ping = "{\"id\":1,\"method\":\"ping\",\"params\":{\"é\":\"\n\"}}".replace("\n", "ü".repeat(40000));
	talk(f"Content-Length: {ping.length}\r\nContent-Type: x\r\n\r\n{ping}\r\n");
	talk("\n{\"id\":\"a\",\"method\":\"ping\",\"params\":null}\r\ncontent-length:25\n\n{\"id\":3,\"method\":\"none\"} []");
	talk("{\"method\":\"note\"}\n{broken}\n{\"id\":4}\n{\"id\":5,\"jsonrpc\":\"1.0\",\"method\":\"ping\"}\n{\"id\":6,\"method\":\"ping\",\"params\":[]}\n");
	for text in ["Content-Length: 5\n\n{}", "Content-Length: -5\n\n{}", "Content-Length: +2\n\n{}", "X\n\n{}", "X: 1\n\n{}", "Content-Length: 1\nContent-Length: 1\n\n{", "Content-Length: 5", ""] {
		talk(text);
	}
	Console.print(JSONRPC.notification("ready", {"now": JSONValue.Bool(true)}));
}
"""


class JSONRPC(unittest.TestCase):
    def test_messages_in_a_stream(self):
        with tempfile.TemporaryDirectory() as home:
            package = Path(home, "Talk")
            package.mkdir()
            (package / "btrc.toml").write_text(manifest("Talk", "Library.Core", "Library.Net"))
            (package / "Main.btrc").write_text(PROGRAM)
            result = build(package, Path(home, "store"))
            self.assertEqual(result.diagnostics, [])
            ran = subprocess.run([result.executable], capture_output=True, text=True, timeout=60)
            self.assertEqual((ran.returncode, ran.stderr), (0, ""))
        (count, long), (both, forms), (five, refused), *ends, note = map(json.loads, ran.stdout.splitlines())
        head, body = long.split("\r\n\r\n")
        self.assertEqual((count, head), (1, f"Content-Length: {len(body.encode())}"))
        self.assertEqual(json.loads(body), {"jsonrpc": "2.0", "id": 1, "result": {"é": "ü" * 40000}})
        line, framed = forms.split("\n", 1)
        self.assertEqual((both, json.loads(line)), (3, {"jsonrpc": "2.0", "id": "a", "result": {}}))
        head, rest = framed.split("\r\n\r\n")
        size = int(head.split(": ")[1])
        self.assertEqual(json.loads(rest[:size]), {
            "jsonrpc": "2.0", "id": 3, "error": {"code": -32601, "message": "no such method", "data": 5}})
        self.assertEqual(json.loads(rest[size:])["error"]["code"], -32600)
        self.assertEqual((five, [(each["id"], each["error"]["code"]) for each in map(json.loads, refused.splitlines())]),
                         (5, [(None, -32700), (4, -32600), (5, -32600), (6, -32602)]))
        self.assertEqual(ends, [
            "the stream ended after 2 of the 5 bytes of a message", "the length of a message can't be '-5'",
            "the length of a message can't be '+2'", "a line of a message's header has no ':'",
            "a message has no Content-Length header", "a message has two Content-Length headers",
            "the stream ended in the header of a message", [0, ""]])
        self.assertEqual(note, {"jsonrpc": "2.0", "method": "ready", "params": {"now": True}})


if __name__ == "__main__":
    unittest.main()
