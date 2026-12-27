# btrc

Write once and ship truly native apps on iOS, macOS, iPadOS, Windows, Android, Linux, and Web. Across every platform, your apps are fast, memory-safe (no tracing garbage collector), GPU-accelerated, and small (KB to a few MB). The compiler and its batteries-included standard library are open source, with familiar syntax close to Java, C#, and TypeScript so both coding agents and human reviewers are immediately productive.

## Why another language?

Building cross-platform native software today means choosing which pain you want to live with. Ship a web wrapper and a simple window becomes a 150 MB executable taking half a gigabyte of RAM. Go native and you split your codebase across Swift, Kotlin, C++, and JavaScript, forcing both humans and coding agents to juggle incompatible toolchains, separate platform bugs, and duplicated feature work.

Every existing "write once, run anywhere" stack carries a catch: browser bloat, tracing GC pauses in realtime graphics and audio, no unified GPU shaders, borrow-checker friction on everyday UI code, or missing platforms. Those compromises hit products directly. Apps grow too large for cellular downloads on Apple's App Store and Google Play, start slowly, feel sluggish, and drain battery, or teams simply skip platforms because maintaining another native codebase costs too much.

### What a stack built today needs

- Cross-platform (write once, deploy everywhere): one codebase across iOS, macOS, iPadOS, Windows, Android, Linux, and Web with real OS controls and no `#ifdef` forests.
- Open source: no closed SDKs or proprietary runtimes hiding bloat, platform bugs, or security flaws behind black boxes that engineers and agents cannot inspect or fix.
- Fast: ahead-of-time native code without interpreter overhead or stop-the-world GC pauses that drop frames or glitch realtime audio.
- Native: real platform widgets, menus, dialogs, accessibility, and gestures, without shipping an embedded browser or heavy VM.
- GPU accelerated: compute, vertex, and pixel shaders written in the same language with checked CPU/GPU layouts, emitting Metal, Vulkan, Direct3D 12, CUDA, and WebGPU.
- Memory-safe: automatic safety by default so leaks, buffer overflows, and use-after-free bugs do not slip into production at the pace coding agents write code.
- Verification in shipping code: null safety, linear resource cleanup, UI-thread non-blocking checks, `@realtime` rules, bounds proofs, and contracts checked directly on the code you ship.
- Supply-chain safe: networking, TLS, crypto, compression, JSON, TOML, audio, images, GPU, ML, native UI, and hardware built into the standard library with zero third-party native dependencies.
- Reproducible packages: declarative manifests and content-addressed lockfiles instead of ad-hoc build scripts and fragile vendoring.
- In-distribution for agents and easy for humans to review: plain, familiar syntax without macro puzzles or lifetime gymnastics so agents spend retries on product work and humans can actually review what lands.
- Extensible with plugins: a sandboxed in-language VM (`Library.Scripting`) so apps do not have to embed Lua or JavaScript or expose host memory through native plugins.
- Reuse existing libraries: declarative bindings over real C, Objective-C, C++, Java, WinRT/COM, and Web IDL declarations so teams can call existing code without hand-written glue.

## btrc is a sin eater

No existing language checks every box above because solving all of them together is a large undertaking with no obvious commercial return. With coding agents helping build and verify the foundation, a small team can take it on.

Instead of forcing every application codebase to carry platform glue, `#ifdef` branches, bloated browser shells, brittle FFI wrappers, and sprawling lockfiles, btrc acts as a [sin eater](https://en.wikipedia.org/wiki/Sin-eater). The language, compiler, and standard library absorb that complexity once, while manual overrides let you take control whenever an app wants something custom.

| Capability | btrc | Rust | Swift | TypeScript / Electron | Go | C / C++ | Zig |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Fast, small native binaries (KB/MB), no GC pauses | Yes | Yes | Yes | No | No (GC) | Yes | Yes |
| Memory-safe without borrow-checker friction | Yes | Borrow checker | Yes | Yes (GC) | Yes (GC) | No | No |
| Built-in compile-time effects (`@realtime`, `@ui`, `@closes`) | Yes | Partial | Partial | No | No | External | No |
| Declarative native bindings (C, C++, ObjC, Java, WinRT, Web IDL) | Yes | FFI / `unsafe` | Interop layer | Native glue | `cgo` | Partial | C native |
| Unified CPU + GPU shaders (Metal, Vulkan, D3D12, CUDA, WebGPU) | Yes | External crates | Metal only | No | No | No | No |
| Native UI + batteries-included stdlib (all 7 platforms) | Yes | No | Apple-first | Webview only | Partial | No | No |
| In-distribution syntax for agents & fast human review | Yes | Steep | Moderate | Yes | Yes | Rough | Moderate |
| Built-in sandboxed plugins in the same language | Yes | No | No | Partial | No | No | No |
| Open-source compiler, stdlib, and package manager | Yes | Yes | Yes | External npm | Yes | Partial | Yes |

## How it works

btrc is built as a data-driven compiler of compilers. The language (`spec/language/*.btrd`), foreign binding conventions (`spec/conventions/*.btrd`), and CPU/GPU targets (`spec/targets/*.btrd`) are declarative specification files validated against `spec/schema.btrd`. The compiler engine (`engine/python/btrc/`) reads those files without hardcoding language keywords or targets, running on a parallel, content-addressed, query-based incremental build graph. Most developer tools (`binder`, `declaration-readers`, `formatter`, `shader-writer`, `packages`, `btrc-editor`, `btrc-docs`, `btrc-test`, `btrc-dev`, `btrc-drive`, and `testkit`) are already written in btrc; the self-hosted compiler (`btrcc`) comes next once the foundation settles.

- Strict ISO C11 and WebAssembly output: CPU code emits clean, `-pedantic-errors` ISO C11 compiled by Clang, GCC, Zig/MSVC, or WASI/Emscripten. You keep standard native codegen, debuggers (`btrc-build debug` over `lldb-dap`), and sanitizers (ASan, UBSan, TSan) with zero VM overhead.
- Memory management without a GC: heap classes use automatic reference counting with a 16-byte header (whose refcount is atomic only when an object can cross threads), `@weak` references, cycle collection, borrowed non-reassigned locals, and non-escaping interface devirtualization. Value `struct`s carry zero header overhead, and `Pool`/`Arena`/`SlabPool` handle hot-loop allocation. Ordinary packages cannot touch raw pointers (`Address<T>` is limited to runtime packages).
- Compile-time rules on shipping code: `@closes` tracks linear resource cleanup, `@exclusive` checks unique handover, `@realtime` forbids allocations, locks, blocking I/O, and unbounded loops, `@ui` keeps blocking work off the UI thread, `@contract` checks preconditions and postconditions, `@range`/`@proven` eliminate checked bounds where proven, and user-defined `@effect`/`@forbids` annotations check cross-module call graphs.
- First-class GPU shaders: mark functions `@gpu(compute)`, `@gpu(vertex)`, or `@gpu(pixel)` using plain value structs. The compiler checks GPU legality and CPU/GPU struct layouts at compile time, then emits Metal (MSL), Vulkan (SPIR-V), Direct3D 12 (DXIL), CUDA (PTX), and WebGPU (WGSL).
- Native UI and batteries-included stdlib: the entire standard library (`stdlib/`) is written in btrc with zero hand-written C files in the repository, covering `Core`, `Commands` (universal undo/redo), `Geometry`, `Fonts`, `System`, `Net` (TLS 1.3 with X25519MLKEM768, HTTP/1.1, HTTP/2, WebSocket, DNS), `Crypto`, `GPU`, `Audio`, `Image`, `ML`, `Hardware` (USB host/gadget/USB-IP, HID, BLE, Classic Bluetooth HIDP), `Game`, `Scripting`, `UI`, and `Testing`. `Library.UI` maps to real platform toolkits: AppKit on macOS, UIKit on iOS and iPadOS, WinUI 3 and Win32 on Windows, GTK 4/libadwaita and Qt 6/Breeze on Linux (including D-Bus `StatusNotifierItem` trays), Android Views / Material 3 Expressive on Android, and real DOM on Web, plus an opt-in GPU-drawn mode (`Library.UI.Drawn`) with 7 themes.
- Declarative native interop: `[[native.bindings]]` in `btrc.toml` reads real C, Objective-C, C++, JVM `.class`/`.jar`, WinRT `.winmd`, and Web IDL declarations directly, generating typed classes with checked ownership (`unique`, `counted`, `borrowed`), callbacks, delegates, and COM sinks.

## There is no free lunch

btrc solves those problems, at real tradeoffs we think are worth paying. If you disagree, PRs are welcome (or use another language).

- Heap class instances carry a 16-byte ARC header and refcounting overhead. Non-atomic counts for single-thread objects and borrowed-local elision avoid most traffic; for millions of dense entities, use value `struct`s (zero header overhead) or pools. Even 1 million heap objects (+16 MB) stays well below an embedded browser shell.
- Monomorphized generics trade a small amount of binary size for zero runtime dispatch overhead.
- Emitting C11 adds a front-end step before Clang, GCC, or MSVC builds native machine code, offset by the content-addressed incremental build cache and parallel module builds.
- The compiler engine is still Python (`btrcpy`) today; the self-hosted `btrcc` port is planned after the language and standard library finish settling.
- Young, opinionated ecosystem shaped by taste and real usage of the language.

## What it looks like

### Ordinary code

```btrc
interface Priced {
	i64 cents();
}

class Item implements Priced {
	public string name;
	public i64 price;

	public Item(string name, i64 price) {
		self.name = name;
		self.price = price;
	}

	public i64 cents() {
		return self.price;
	}

	public string label() {
		i64 dollars = self.price / 100;
		i64 rem = self.price % 100;
		string pad = rem < 10 ? "0" : "";
		return f"{self.name}: {dollars}.{pad}{rem}";
	}
}

void main() {
	Vector<Item> cart = [Item("coffee", 350), Item("bagel", 275), Item("orange", 95)];
	i64 total = 0;
	for item in cart {
		Console.print(item.label());
		total += item.cents();
	}
	Vector<Item> cheap = cart.filter((Item i) => i.cents() < 300);
	Console.print(f"{cart.length} items, {cheap.length} under 3.00, {total} cents total");
}
```

```text
coffee: 3.50
bagel: 2.75
orange: 0.95
3 items, 2 under 3.00, 720 cents total
```

No manual `free`, no `strlen`, no `printf` format strings, and no header files. Each `Item` is reference counted and released when `cart` leaves scope.

### Native UI with built-in undo

Every app builds against one declarative `UI` and `Commands` API. Platform defaults (menus, dialogs, keyboard shortcuts, accessibility, light/dark/high-contrast themes, and materials like Liquid Glass, Mica, and libadwaita) work out of the box without naming an OS:

```btrc
import Library.Commands.{Commands, Parameter};
import Library.UI.View.{UI, View};

class Model {
	public const Parameter celsius;

	public Model(Commands commands) {
		self.celsius = commands.number("celsius", "Celsius", 20, min = -40, max = 100);
	}

	public i64 fahrenheit { get => i64(Math.round(self.celsius.value * 9.0 / 5.0 + 32.0)); }
}

void main() {
	UI.run((commands) => {
		Model model = Model(commands);
		View body = UI.column([
			UI.label(f"{model.celsius.text} °C is {model.fahrenheit} °F"),
			UI.slider(model.celsius),
		]);
		return [UI.window("Temperature", 480, 320).body(body)];
	});
}
```

That same code runs natively on macOS, iOS, iPadOS, Windows, Linux (GTK 4 or Qt 6), Android, and Web, or in GPU-drawn mode with `Library.UI.Drawn`.

### GPU compute

Mark a kernel `@gpu(compute)` and use ordinary value structs and buffers. The compiler checks layout and legality at compile time and emits Metal, SPIR-V, DXIL, PTX, or WGSL for the target:

```btrc
@gpu(compute) void sgdUpdate(ReadWriteBuffer<f32> weights, ReadBuffer<f32> gradients, f32 lr, u32 count) {
	u32 i = GPU.globalId().x;
	if (i < count) {
		f32 w = weights[i];
		weights[i] = w - lr * (gradients[i] + f32(0.001) * w);
	}
}
```

### Declarative native bindings

Native interop is declared in `btrc.toml`. Point the manifest at a real header, name the symbols you use, and declare resource ownership:

```c
/* sessions.h */
typedef struct Session Session;

Session *session_open(const char *name);
int      session_count(Session *session);
void     session_close(Session *session);
```

```toml
[[native.bindings]]
module = "MyApp.Sessions"
header = ["sessions.h"]
symbols = ["session_open", "session_count", "session_close"]

[native.bindings.resources.Session]
ownership = "unique"
release = "session_close"
closes = true
```

```btrc
import MyApp.Sessions;

void demo() {
	Session? session = session_open("library");
	if (session == null) {
		throw StateError("cannot open the session");
	}
	try {
		Console.print(f"{session_count(session)} entries");
	} finally {
		session.close();
	}
}
```

The compiler reads the real header with the build's C compiler so types never drift, enforces `close()` on every path (`closes = true`), and runs `session_close` automatically if left to the destructor.

## Repository layout

- `spec/`: declarative language (`.btrd`), binding conventions, CPU/GPU target templates, schema (`spec/schema.btrd`), and manifest schema (`spec/manifest.toml`).
- `engine/python/btrc/`: the reference compiler engine (`btrcpy` / `btrc-build`), scheduler, incremental build graph, and content-addressed store.
- `stdlib/`: pure-btrc standard library packages (`Core`, `Commands`, `Geometry`, `Fonts`, `System`, `Net`, `Crypto`, `GPU`, `Audio`, `Image`, `ML`, `Hardware`, `Game`, `Scripting`, `UI`, `Testing`, and `Interop`).
- `tools/`: btrc-written developer tools (`binder`, `declaration-readers`, `formatter`, `shader-writer`, `packages`, `declarations`, `btrc-editor`, `btrc-docs`, `btrc-test`, `btrc-dev`, `btrc-drive`, `testkit`, and platform bundlers).
- `nix/lib/`: Nix flake builders (`lib.buildPackage`, `lib.withTestkit`, `lib.vmTest`).
- `tests/`: compiler tests, corpus packages, migrated btrc test suites, limits (`tests/test_limits.py`), and speed benchmarks (`tests/benchmark.py`).
- `limits.toml` and `AGENTS.md`: enforced code-size, purity, and architecture rules.

## Quick start

Nix provides the pinned Python 3.14 and C/SDK toolchains:

```bash
git clone https://github.com/btr-apps/btrc.git
cd btrc
nix build .#btrc                   # btrc-build, btrcpy, btrc-format, btrc-lsp, btrcdoc, btrc-test
nix run .#btrc-build -- run tests/corpus/Hello --trace
```

Create a starter app with a window, undoable command model, and test suite:

```bash
nix run .#btrc-build -- new MyApp
nix run .#btrc-build -- test MyApp/tests
nix run .#btrc-build -- run MyApp
```

Run the compiler limits and test suite:

```bash
nix develop -c python3 -B tests/test_limits.py
nix flake check
```

## Documentation

API documentation is generated from `///` and `//!` doc comments in the source, and fenced samples are compiled and tested with `btrc-build`:

```bash
nix run .#btrc-build -- docs stdlib/Core --out build/docs/Core
nix run .#btrc-build -- docs-test stdlib/Core
```

Read [AGENTS.md](AGENTS.md) for the compiler architecture, phase map, and enforced limits in [limits.toml](limits.toml).

## License

MIT. See [LICENSE](LICENSE).
