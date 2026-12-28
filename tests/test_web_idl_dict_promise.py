"""Web IDL dictionaries, unions, sequences, records, optional params, and Promise<T> bindings in headless Chrome."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "engine" / "python"), str(ROOT / "tests")]

from btrc import build  # noqa: E402
from manifests import manifest  # noqa: E402
from tests import web_chrome  # noqa: E402
from tests.devices import Streams, device  # noqa: E402
from tests.devices.page import Page  # noqa: E402

LANGUAGE = ROOT / "spec"

HARNESS_IDL = """
interface Box {
	readonly attribute DOMString tag;
};

dictionary BaseOpts {
	DOMString label = "default-label";
};

dictionary InnerDict {
	required unsigned long id;
	double weight = 2.5;
};

dictionary FullOpts : BaseOpts {
	required DOMString name;
	unsigned long? count;
	boolean enabled = true;
	InnerDict? inner;
	sequence<DOMString> tags;
	sequence<InnerDict> items;
	sequence<Box?> boxes;
	record<DOMString, double> weights;
	record<DOMString, unsigned long long> limits;
	record<DOMString, DOMString> meta;
};

partial dictionary FullOpts {
	DOMString? extra;
};

typedef (Box or InnerDict) BoxOrInner;

callback SyncHook = undefined ();

interface TestIDL {
	static Box makeBox(DOMString tag);
	static DOMString inspectOpts(FullOpts opts, optional unsigned long scale, optional DOMString suffix);
	static DOMString inspectUnion(BoxOrInner target);
	static DOMString inspectSeqs(sequence<unsigned long> nums, sequence<DOMString> words);
	static Promise<undefined> resolveVoid(unsigned long delayMs);
	static Promise<unsigned long> resolveNum(unsigned long value);
	static Promise<DOMString> resolveText(DOMString value);
	static Promise<Box?> resolveBox(boolean giveNull, DOMString tag);
	static Promise<ArrayBuffer> resolveBytes(unsigned long n);
	static Promise<unsigned long> rejectNow(DOMString reason);
	static undefined runSyncHook(SyncHook cb);
};
"""

HARNESS_JS = """
(() => {
	class Box {
		constructor(tag) { this.tag = tag; }
	}
	const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
	globalThis.TestIDL = {
		makeBox(tag) { return new Box(tag); },
		inspectOpts(opts, scale, suffix) {
			const keys = Object.keys(opts).sort();
			const hasCount = "count" in opts;
			const hasExtra = "extra" in opts;
			const hasInner = "inner" in opts;
			const boxes = opts.boxes ? opts.boxes.map((b) => (b === null ? "null" : b.tag)) : null;
			const items = opts.items ? opts.items.map((x) => `${x.id}:${x.weight}`) : null;
			const weights = opts.weights ? Object.entries(opts.weights).sort().map(([k, v]) => `${k}=${v}`) : null;
			const limits = opts.limits ? Object.entries(opts.limits).sort().map(([k, v]) => `${k}=${v}`) : null;
			const meta = opts.meta ? Object.entries(opts.meta).sort().map(([k, v]) => `${k}=${v}`) : null;
			return JSON.stringify({
				keys, label: opts.label, name: opts.name, hasCount, count: opts.count ?? null,
				enabled: opts.enabled, hasInner, inner: opts.inner ?? null,
				tags: opts.tags ?? null, items, boxes, weights, limits, meta, hasExtra, extra: opts.extra ?? null,
				scale: scale === undefined ? "undef" : scale, suffix: suffix === undefined ? "undef" : suffix,
			});
		},
		inspectUnion(target) {
			if (target instanceof Box) return `box:${target.tag}`;
			return `dict:${target.id}:${target.weight}`;
		},
		inspectSeqs(nums, words) {
			return `${Array.from(nums).join("+")}|${words.join(",")}`;
		},
		async resolveVoid(delayMs) { await sleep(delayMs); },
		async resolveNum(value) { await sleep(2); return value * 3 + 1; },
		async resolveText(value) { await sleep(2); return `echo:${value}`; },
		async resolveBox(giveNull, tag) { await sleep(2); return giveNull ? null : new Box(tag); },
		async resolveBytes(n) {
			await sleep(2);
			const buf = new ArrayBuffer(n);
			const view = new Uint8Array(buf);
			for (let i = 0; i < n; i += 1) view[i] = (i * 7 + 3) & 255;
			return buf;
		},
		async rejectNow(reason) { await sleep(2); throw new Error(reason); },
		runSyncHook(cb) { setTimeout(cb, 5); },
	};
})();
"""

MAIN_SRC = """import Library.Core.Time.Clock;
import TestPkg.RawIDL;

void main() {
	Box a = TestIDL_makeBox("alpha");
	Box b = TestIDL_makeBox("beta");

	// Minimal dict: only required field set, defaults applied, optional null fields omitted.
	FullOpts minimal = FullOpts("first");
	Console.print(f"min={TestIDL_inspectOpts(minimal)}");

	// Full dict: inherited label, partial extra, nested dict, sequences, nullable handles, records, optional params.
	Map<string, f64> weights = {"b": 1.5, "a": 0.25};
	Map<string, u64> limits = {"max": 65536};
	Map<string, string> meta = {"env": "web"};
	FullOpts full = FullOpts(
		"second",
		label = "custom",
		count = 42,
		enabled = false,
		inner = InnerDict(7, weight = 4.25),
		tags = ["x", "y"],
		items = [InnerDict(1), InnerDict(2, weight = 9.0)],
		boxes = [a, null, b],
		weights = weights,
		limits = limits,
		meta = meta,
		extra = "partial-ok",
	);
	Console.print(f"full={TestIDL_inspectOpts(full, 9, "end")}");

	// Unions: handle vs dictionary.
	Console.print(f"u1={TestIDL_inspectUnion(BoxOrInner.Box(a))}");
	Console.print(f"u2={TestIDL_inspectUnion(BoxOrInner.InnerDict(InnerDict(5, weight = 3.5)))}");

	// Sequences.
	MemoryRange<u32> nums = MemoryRange.allocate<u32>(3);
	nums[0] = 10;
	nums[1] = 20;
	nums[2] = 30;
	Console.print(f"seqs={TestIDL_inspectSeqs(nums, ["red", "green"])}");

	// Promises: void, scalar, string, nullable handle (non-null & null), ArrayBuffer, rejection.
	TestIDL_resolveVoid(5);
	Console.print("pvoid=ok");
	Console.print(f"pnum={TestIDL_resolveNum(14)}");
	Console.print(f"ptext={TestIDL_resolveText("hello")}");
	Box? got = TestIDL_resolveBox(false, "async-box");
	Console.print(f"pbox1={got == null ? "null" : Box_tag(got)}");
	Box? none = TestIDL_resolveBox(true, "unused");
	Console.print(f"pbox2={none == null ? "null" : Box_tag(none)}");
	MemoryRange<u8> bytes = TestIDL_resolveBytes(5);
	Console.print(f"pbytes={bytes.length}:{bytes[0]},{bytes[1]},{bytes[4]}");
	try {
		TestIDL_resolveNum(0);
		TestIDL_rejectNow("boom-42");
		Console.print("preject=unexpected");
	} catch (PlatformError err) {
		Console.print(f"preject={err.message().contains("boom-42")}");
	}

	// Calling an async Promise inside a synchronous JS callback (canWait == 0) must fail cleanly.
	string hookStatus = "unrun";
	PlatformError? hookErr = null;
	OnSyncHook hook = OnSyncHook(() => {
		try {
			TestIDL_resolveNum(1);
			hookStatus = "unexpected";
		} catch (PlatformError err) {
			hookErr = err;
			hookStatus = "caught";
		} catch (IError err) {
			hookStatus = "err";
		}
	});
	try {
		runSyncHook(hook);
		Clock.sleepMillis(40);
	} finally {
		hook.close();
	}
	PlatformError? captured = hookErr;
	if (captured != null) {
		hookStatus = captured.message().contains("Promise") ? "blocked-ok" : f"other:{captured.message()}";
	}
	Console.print(f"syncHook={hookStatus}");
}
"""


def make_idl_package(folder: Path) -> Path:
    pkg = folder / "TestPkg"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "harness.webidl").write_text(HARNESS_IDL)
    toml = manifest("TestPkg", "Library.Core") + """
[[native.bindings]]
module = "TestPkg.RawIDL"
os = ["web"]
conventions = "web"
idl = ["harness.webidl"]
symbols = [
	"Box.tag",
	"TestIDL.makeBox", "TestIDL.inspectOpts", "TestIDL.inspectUnion", "TestIDL.inspectSeqs",
	"TestIDL.resolveVoid", "TestIDL.resolveNum", "TestIDL.resolveText",
	"TestIDL.resolveBox", "TestIDL.resolveBytes", "TestIDL.rejectNow",
]

[native.bindings.overrides]
"TestIDL.resolveVoid".blocking = "io"
"TestIDL.resolveNum".blocking = "io"
"TestIDL.resolveText".blocking = "io"
"TestIDL.resolveBox".blocking = "io"
"TestIDL.resolveBytes".blocking = "io"
"TestIDL.rejectNow".blocking = "io"

[[native.bindings.callbacks]]
name = "OnSyncHook"
thread = "caller"
mode = "c"
params = [{ name = "context", role = "context", c-type = "void *" }]
calls = [{ name = "runSyncHook", symbol = "TestIDL.runSyncHook", fn = "cb", ctx = "cbContext" }]
"""
    (pkg / "btrc.toml").write_text(toml)
    (pkg / "Main.btrc").write_text(MAIN_SRC)
    return pkg


class WebIDLDictPromiseTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory(prefix="btrc-webidl-")
        self.addCleanup(self._dir.cleanup)
        self.folder = Path(self._dir.name)

    def test_web_idl_dictionary_and_promise_binding_shapes(self):
        pkg = make_idl_package(self.folder)
        res = build.build(pkg, self.folder / "store", jobs=4, language=LANGUAGE, target="web")
        self.assertEqual(res.diagnostics, [])
        generated = next((pkg / "build").rglob("*RawIDL.btrc")).read_text()
        self.assertIn("public struct FullOpts {", generated)
        self.assertIn("public string name;", generated)
        self.assertIn('public string label = "default-label";', generated)
        self.assertIn("public string? extra = null;", generated)
        self.assertIn("public enum BoxOrInner {", generated)
        self.assertIn('@externWasm("dict",', generated)
        self.assertIn('@externWasm("~static", "TestIDL", "resolveNum"', generated)
        self.assertIn("hlp_wasmError()", generated)

    def test_web_idl_dictionaries_and_promises_live_in_chrome(self):
        from unittest import mock
        from tests.devices import page as page_mod
        if why := device("chrome").missing():
            self.skipTest(f"Chrome unavailable: {why}")
        pkg = make_idl_package(self.folder / "live")
        for page_name in ("chrome-one-thread", "chrome"):
            with self.subTest(page=page_name):
                program = device(page_name).built(pkg)
                injected = f"<script data-btrc>{HARNESS_JS}</script>" + page_mod.OURS
                with (mock.patch.object(page_mod, "OURS", injected), Page(program, [], self.folder, {}) as page,
                      web_chrome.Chrome(seconds=180) as chrome, tempfile.TemporaryFile() as output):
                    chrome.open(page.url)
                    status = page.result(180, Streams(0, output, output), chrome.told)
                    output.seek(0)
                    text = output.read().decode()
                    self.assertEqual(status, 0, f"{text}\n{chrome.told()}")
                    lines = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
                    self.assertIn('"name":"first"', lines["min"])
                    self.assertIn('"label":"default-label"', lines["min"])
                    self.assertIn('"hasCount":false', lines["min"])
                    self.assertIn('"hasInner":false', lines["min"])
                    self.assertIn('"hasExtra":false', lines["min"])
                    self.assertIn('"enabled":true', lines["min"])
                    self.assertIn('"scale":"undef"', lines["min"])
                    self.assertIn('"suffix":"undef"', lines["min"])
                    self.assertIn('"name":"second"', lines["full"])
                    self.assertIn('"label":"custom"', lines["full"])
                    self.assertIn('"hasCount":true,"count":42', lines["full"])
                    self.assertIn('"enabled":false', lines["full"])
                    self.assertIn('"inner":{"id":7,"weight":4.25}', lines["full"])
                    self.assertIn('"tags":["x","y"]', lines["full"])
                    self.assertIn('"items":["1:2.5","2:9"]', lines["full"])
                    self.assertIn('"boxes":["alpha","null","beta"]', lines["full"])
                    self.assertIn('"weights":["a=0.25","b=1.5"]', lines["full"])
                    self.assertIn('"limits":["max=65536"]', lines["full"])
                    self.assertIn('"meta":["env=web"]', lines["full"])
                    self.assertIn('"hasExtra":true,"extra":"partial-ok"', lines["full"])
                    self.assertIn('"scale":9,"suffix":"end"', lines["full"])
                    self.assertEqual(lines["u1"], "box:alpha")
                    self.assertEqual(lines["u2"], "dict:5:3.5")
                    self.assertEqual(lines["seqs"], "10+20+30|red,green")
                    self.assertEqual(lines["pvoid"], "ok")
                    self.assertEqual(lines["pnum"], "43")
                    self.assertEqual(lines["ptext"], "echo:hello")
                    self.assertEqual(lines["pbox1"], "async-box")
                    self.assertEqual(lines["pbox2"], "null")
                    self.assertEqual(lines["pbytes"], "5:3,10,31")
                    self.assertEqual(lines["preject"], "true")
                    if page_name == "chrome-one-thread":
                        self.assertEqual(lines["syncHook"], "blocked-ok")


if __name__ == "__main__":
    unittest.main()
