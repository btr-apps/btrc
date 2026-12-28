# btrc

Write once and ship native apps on iOS, macOS, iPadOS, Windows, Android, Linux, and Web. Apps compile ahead of time to small native binaries (around 50 KB for a CLI release binary, a few MB for a full GUI app), run with automatic reference counting and no tracing garbage collector, and use syntax close to Java, C#, and TypeScript so both coding agents and human reviewers are immediately productive.

## Why another language?

Building cross-platform native software today means picking which pain you want to live with. Ship a web wrapper and a simple window turns into a 150 MB executable taking half a gigabyte of RAM. Go native and you split the codebase across Swift, Kotlin, C++, and JavaScript, leaving humans and coding agents to juggle incompatible toolchains, separate platform bugs, and duplicated work.

Every existing "write once, run anywhere" stack carries a catch: browser bloat, tracing GC pauses in realtime graphics and audio, no unified GPU shaders, borrow-checker friction on everyday UI code, or missing platforms. Those compromises hit products directly. Apps grow too large for cellular downloads on the App Store and Google Play, start slowly, drain battery, or skip platforms because maintaining another native codebase costs too much.

### What a stack built today needs

- Cross-platform (write once, deploy everywhere): one codebase across iOS, macOS, iPadOS, Windows, Android, Linux, and Web with real OS controls and no `#ifdef` forests.
- Open source: no closed SDKs or proprietary runtimes hiding bloat, platform bugs, or security flaws behind black boxes that engineers and agents cannot inspect or fix.
- Fast: ahead-of-time native code without interpreter overhead or stop-the-world GC pauses that drop frames or glitch realtime audio.
- Native: real platform widgets, menus, dialogs, accessibility, and gestures, without shipping an embedded browser or heavy VM.
- GPU accelerated: compute, vertex, and pixel shaders in the same language with checked CPU/GPU layouts and native shader output for each platform.
- Memory-safe: automatic safety by default so leaks, buffer overflows, and use-after-free bugs do not slip into production at the pace coding agents write code.
- Verification on shipping code: null safety, linear resource cleanup, UI-thread non-blocking checks, realtime rules, bounds proofs, and runtime contracts on the code you ship.
- Minimal supply-chain surface: core networking, TLS, crypto, compression, JSON, TOML, audio, images, GPU, ML, native UI, and hardware built into the standard library with no third-party package sprawl.
- Reproducible packages: declarative manifests and content-addressed lockfiles with verified file hashes.
- In-distribution for agents and easy for humans to review: plain, familiar syntax without macro puzzles or lifetime gymnastics so agents spend retries on product work and humans can review what lands.
- Extensible with plugins: a built-in sandboxed scripting VM (`Library.Scripting`) so apps can run user scripts safely without embedding Lua or JavaScript or loading untrusted native libraries.
- Reuse existing libraries: declarative bindings over real C, Objective-C, Java, WinRT/COM, C++ (Qt 6 / Itanium ABI), and Web IDL declarations without hand-written glue code.

## btrc is a sin eater

No existing language checks every box above because solving all of them together is a large undertaking with no obvious commercial return. With coding agents helping build and verify the foundation, a small team can take it on.

Instead of forcing every application codebase to carry platform glue, `#ifdef` branches, browser shells, brittle FFI wrappers, and sprawling lockfiles, btrc acts as a [sin eater](https://en.wikipedia.org/wiki/Sin-eater). The language, compiler, and standard library absorb that complexity once, while manual overrides let an app take control when it wants something custom.

| Capability | btrc | Rust | Swift | TypeScript / Electron | Go | C / C++ | Zig |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| Fast, small native binaries (KB/MB), no GC pauses | Yes | Yes | Yes | No | No (GC) | Yes | Yes |
| Memory-safe without borrow-checker friction | Yes | Borrow checker | Yes | Yes (GC) | Yes (GC) | No | No |
| Built-in effect checks (`@realtime`, `@ui`, `@closes`, `@send`) | Yes | Partial | Partial | No | No | External | No |
| Declarative native bindings (C, ObjC, Java, WinRT, Web IDL, Qt C++) | Yes | FFI / `unsafe` | Interop layer | Native glue | `cgo` | Partial | C native |
| Unified CPU + GPU shaders (MSL, SPIR-V, DXIL, PTX, WGSL) | Yes | External crates | Metal only | No | No | No | No |
| Native UI + batteries-included stdlib (all 7 platforms) | Yes | No | Apple-first | Webview only | Partial | No | No |
| In-distribution syntax for agents & fast human review | Yes | Steep | Moderate | Yes | Yes | Rough | Moderate |
| Built-in sandboxed scripting VM for plugins | Yes | No | No | Partial | No | No | No |
| Open-source compiler, stdlib, and package manager | Yes | Yes | Yes | External npm | Yes | Partial | Yes |

## How it works

btrc is a data-driven compiler of compilers. The language (`spec/language/*.btrd`), foreign binding conventions (`spec/conventions/*.btrd`), and CPU/GPU targets (`spec/targets/*.btrd`) are declarative spec files validated against `spec/schema.btrd`. The reference compiler (`engine/python/btrc/`) reads those files and builds on a parallel, content-addressed, incremental build graph. Most developer tools (`binder`, `declaration-readers`, `formatter`, `shader-writer`, `packages`, `declarations`, `btrc-editor`, `btrc-docs`, `btrc-test`, `btrc-dev`, `btrc-drive`, and `testkit`) are already written in btrc, with the self-hosted compiler (`btrcc`) coming next.

- Strict ISO C11 and WebAssembly output: CPU code emits `-pedantic-errors` ISO C11 compiled by Clang, GCC, or `zig cc` (Windows via `windows-gnu`, Android via NDK Clang, and Web via `wasm32-wasi-musl` with SIMD128, optional `wasm32_threads`, and an embedded browser host). You keep standard native codegen, debuggers (`btrc-build debug` launches `lldb`; `btrc-build dap` speaks DAP for editors), live function hot-reload (`btrc-build live`), and sanitizers (ASan, UBSan, TSan).
- Memory management without a GC: heap classes use automatic reference counting with a 16-byte header (atomic only once an object can cross threads), borrowed non-reassigned locals, and non-escaping interface devirtualization. Non-owning links use `@weak` (including `@weak(self)` captures), direct self-retaining closure cycles are compile errors, and `debug` builds and `btrc-build test` report leaked reference cycles on exit and name which field to mark `@weak`. Value `struct`s have zero header overhead, `ByteArena`, `BufferPool`, and `SlotPool` handle preallocated and frame-scoped memory, and `Address<T>` is restricted to runtime packages.
- Checked rules and contracts: `@closes` enforces linear cleanup across every exit path, `@exclusive` checks unique ownership transfer across threads, `@send` checks thread-safe closures and methods, `@realtime` enforces allocation-free, non-blocking, bounded code (deferring destructors and `free` until leaving realtime scope), `@ui` keeps blocking work off the UI thread, `@range` and `@proven` prove bounds for unchecked fast paths, and `@dataIndependentTiming` enables hardware DIT and wipes registers and stack frames on exit for crypto code. Programs can also declare custom effects and call-graph rules (`annotation @name;` and `@effect(forbids = [...]) annotation @rule;`), alongside runtime `@requires(...)` and `@ensures(...)` contracts checked in every build.
- First-class GPU shaders: mark functions `@gpu(compute)`, `@gpu(vertex)`, or `@gpu(pixel)` using value structs. The compiler checks GPU legality and CPU/GPU layouts at compile time and emits Metal (MSL), Vulkan (SPIR-V), Direct3D 12 (DXIL), CUDA (PTX), and WebGPU (WGSL). Runtime backends cover Metal, Vulkan, Direct3D 12, CUDA compute, WebGPU (falling back to `SoftwareBackend` when WebGPU is unavailable), and `SoftwareBackend`.
- Native UI and standard library: the standard library is written in btrc (with zero hand-written C, Objective-C, C++, Java, or JavaScript files in `stdlib/`, `tools/`, or `engine/`) and covers `Core`, `Commands` (universal undo/redo and CLI parsing), `Geometry`, `Fonts`, `System`, `Net` (TLS 1.3 with X25519MLKEM768, HTTP/1.1, HTTP/2, WebSocket, DNS), `Crypto`, `GPU`, `Audio` (DSP graph, WAV/FLAC/MP3, MIDI, and CoreAudio/PipeWire/ALSA/WASAPI/AAudio/WebAudio devices), `Image` (PNG/JPEG/TIFF/QOI/RAW, color spaces, ICC/EXIF), `ML` (tensors, autograd, GGUF/Safetensors, GPU kernels), `Hardware` (HID, gamepads, USB, BLE, plus Linux USB gadget, USB-IP, and BlueZ HIDP), `Game`, `Scripting` (a sandboxed bytecode VM with `let`/`var`/`fn` and strict instruction, call-depth, memory, and time budgets), `UI`, and `Testing`. `Library.UI` binds directly to OS toolkits: AppKit on macOS, UIKit on iOS and iPadOS, Win32 (or opt-in WinUI 3 via `useWinUI()`) on Windows, GTK 4/libadwaita (or opt-in Qt 6 via `useQt()`) plus D-Bus `StatusNotifierItem` trays on Linux, Material 3 styled Android Views on Android, and real DOM on Web, plus an opt-in drawn mode (`Library.UI.Drawn`) with 7 themes (`Cupertino`, `DesignDistrict`, `Dogpatch`, `MountainView`, `Redmond`, `SanJose`, `SoMa`).
- Declarative native bindings: `[[native.bindings]]` in `btrc.toml` reads real C and Objective-C headers, JVM `.class`/`.jar` files, and Web IDL (interfaces, dictionaries, unions, sequences, records, and `Promise<T>` via JSPI), generating typed classes with `unique`, `counted`, or `borrowed` ownership, `_Static_assert` layout checks, callbacks, Objective-C delegates, and COM sinks. For C++ (Qt 6 / Itanium ABI) and WinRT `.winmd` metadata, `btrc-build bind` generates declarations and wrapper classes once so regular builds stay fast.

## There is no free lunch

btrc solves those problems at real costs we think are worth paying. If you disagree, PRs are welcome (or use another language).

- Heap class instances carry a 16-byte ARC header and refcounting overhead. Single-thread non-atomic counts and borrowed-local elision cut most of the traffic; for millions of dense entities, use value `struct`s (zero header overhead) or `ByteArena`/`SlotPool`. Even 1 million heap objects (+16 MB) stays well below an embedded browser shell.
- Monomorphized generics trade a small amount of binary size for zero runtime dispatch overhead.
- Emitting C11 adds a front-end step before Clang, GCC, or `zig cc` builds native machine code, offset by the content-addressed incremental cache and parallel per-module compilation.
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
		var dollars = self.price / 100;
		var rem = self.price % 100;
		var pad = rem < 10 ? "0" : "";
		return f"{self.name}: {dollars}.{pad}{rem}";
	}
}

void main() {
	var cart = [Item("coffee", 350), Item("bagel", 275), Item("orange", 95)];
	i64 total = 0;
	for item in cart {
		Console.print(item.label());
		total += item.cents();
	}
	var cheap = cart.filter((i) => i.cents() < 300);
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

Apps build against one declarative `UI` and `Commands` API. Menus, dialogs, keyboard shortcuts, accessibility, light/dark/high-contrast appearances, and OS materials work out of the box without naming a platform:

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
		var model = Model(commands);
		var body = UI.column([
			UI.label(f"{model.celsius.text} °C is {model.fahrenheit} °F"),
			UI.slider(model.celsius),
		]);
		return [UI.window("Temperature", 480, 320).body(body)];
	});
}
```

That same code runs with AppKit on macOS, UIKit on iOS and iPadOS, Win32 (or WinUI 3 via `useWinUI()`) on Windows, GTK 4 (or Qt 6 via `useQt()`) on Linux, Android Views on Android, and real DOM on Web, or in drawn mode with a `DrawnTheme`.

### GPU compute

Mark a kernel `@gpu(compute)` and use value structs and buffers. The compiler checks layout and legality at compile time and emits MSL, SPIR-V, DXIL, PTX, or WGSL for the target:

```btrc
@gpu(compute) void sgdUpdate(ReadWriteBuffer<f32> weights, ReadBuffer<f32> gradients, f32 lr, u32 count) {
	var i = GPU.globalId().x;
	if (i < count) {
		var w = weights[i];
		weights[i] = w - lr * (gradients[i] + f32(0.001) * w);
	}
}
```

### Declarative native bindings

Point `btrc.toml` at a real C header, list the symbols you want, and declare resource ownership:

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
	var session = session_open("library");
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

The compiler reads the real header with the build's C compiler so types match the header, enforces `close()` on every path (`closes = true`), and wires `session_close` as the release function so the handle cannot leak or be closed twice.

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
nix build .#btrc                   # btrc-build, btrcpy, btrc-format, btrc-lsp, btrc-editor, btrcdoc, btrc-test, btrc-dev
nix run .#btrc-build -- run tests/corpus/Hello --trace
```

Create a starter app with a window, undoable command model, and test suite:

```bash
nix run .#btrc-build -- new MyApp
nix run .#btrc-build -- test MyApp/tests
nix run .#btrc-build -- live MyApp   # or `run MyApp` without live hot-reload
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
