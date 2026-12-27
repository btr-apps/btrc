# btrc

Write once and ship native apps on iOS, macOS, iPadOS, Windows, Android, Linux, and Web. Compiled btrc programs produce small ahead-of-time native binaries (around 50 KB for a CLI release binary, up to a few MB for a full GUI app), use automatic reference counting with no tracing garbage collector, and share syntax close to Java, C#, and TypeScript so both coding agents and human reviewers can read and write code right away.

## Why another language?

Building cross-platform native software today means picking which pain you want to live with. Ship a web wrapper and a simple window turns into a 150 MB executable taking hundreds of megabytes of RAM. Go native and you split the codebase across Swift, Kotlin, C++, and JavaScript, leaving humans and coding agents to juggle incompatible toolchains, separate platform bugs, and duplicated work.

Every existing "write once, run anywhere" stack carries a catch: browser bloat, tracing GC pauses in realtime graphics and audio, no unified GPU shaders, borrow-checker friction on everyday UI code, or missing platforms. Those compromises hit products directly. Apps grow too large for cellular downloads on the App Store and Google Play, start slowly, drain battery, or skip platforms because maintaining another native codebase costs too much.

### What a stack built today needs

- Cross-platform (write once, deploy everywhere): one codebase across iOS, macOS, iPadOS, Windows, Android, Linux, and Web with real OS controls and no `#ifdef` forests.
- Open source: no closed SDKs or proprietary runtimes hiding bloat, platform bugs, or security flaws behind black boxes that engineers and agents cannot inspect or fix.
- Fast: ahead-of-time native code without interpreter overhead or stop-the-world GC pauses that drop frames or glitch realtime audio.
- Native: real platform widgets, menus, dialogs, accessibility, and gestures, without shipping an embedded browser or heavy VM.
- GPU accelerated: compute, vertex, and pixel shaders written in the same language with checked CPU/GPU layouts and native shader output for each platform.
- Memory-safe: automatic safety by default so leaks, buffer overflows, and use-after-free bugs do not slip into production at the pace coding agents write code.
- Verification on shipping code: null safety, linear resource cleanup, UI-thread non-blocking checks, realtime rules, bounds proofs, and runtime contracts checked on the code you ship.
- Minimal supply-chain surface: core networking, TLS, crypto, compression, JSON, TOML, audio, images, GPU, ML, native UI, and hardware built into the standard library with no third-party package sprawl.
- Reproducible packages: declarative manifests and content-addressed lockfiles with verified file hashes.
- In-distribution for agents and easy for humans to review: plain, familiar syntax without macro puzzles or lifetime gymnastics so agents spend retries on product work and humans can review what lands.
- Extensible with plugins: a built-in sandboxed scripting VM (`Library.Scripting`) so apps do not have to embed Lua or JavaScript or expose host memory through native shared libraries.
- Reuse existing libraries: declarative bindings over real C, Objective-C, Java, WinRT/COM, Qt C++, and Web IDL declarations without hand-written glue code.

## btrc is a sin eater

No existing language checks every box above because solving all of them together is a large undertaking with no obvious commercial return. With coding agents helping build and verify the foundation, a small team can take it on.

Instead of forcing every application codebase to carry platform glue, `#ifdef` branches, browser shells, brittle FFI wrappers, and sprawling lockfiles, btrc acts as a [sin eater](https://en.wikipedia.org/wiki/Sin-eater). The language, compiler, and standard library absorb that complexity once, while manual overrides let an app take control when it needs custom behavior.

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

btrc is built as a data-driven compiler of compilers. The language (`spec/language/*.btrd`), foreign binding conventions (`spec/conventions/*.btrd`), and CPU/GPU targets (`spec/targets/*.btrd`) are declarative specification files validated against `spec/schema.btrd`. The reference compiler engine (`engine/python/btrc/`) reads those files without hardcoding language keywords or target syntax, running on a parallel, content-addressed, query-based incremental build graph. Most developer tools (`binder`, `declaration-readers`, `formatter`, `shader-writer`, `packages`, `declarations`, `btrc-editor`, `btrc-docs`, `btrc-test`, `btrc-dev`, `btrc-drive`, and `testkit`) are written in btrc; the self-hosted compiler (`btrcc`) comes later once the language and standard library settle.

- Strict ISO C11 and WebAssembly output: CPU code emits `-pedantic-errors` ISO C11 compiled by Clang, GCC, or `zig cc` (including Windows via `windows-gnu`, Android via NDK Clang, and Web via `wasm32-wasi-musl` with SIMD128 and optional `wasm32_threads`, bundling its own browser JS/HTML host without Emscripten). You keep standard native codegen, debuggers (`btrc-build debug` launches `lldb`; `btrc-build dap` serves the Debug Adapter Protocol for editors), live function hot-reload (`btrc-build live`), and sanitizers (ASan, UBSan, TSan).
- Memory management without a tracing GC: heap classes use automatic reference counting with a 16-byte header whose count uses atomic operations only once an object can cross threads, alongside borrowed non-reassigned locals and non-escaping value-to-interface devirtualization. Direct self-retaining closure cycles are rejected at compile time (`E0140`), non-owning links use `@weak` (including `@weak(self)` captures), and `debug` builds and `btrc-build test` run an exit-time cycle report (`BTRC_REPORT`) that identifies unreachable rings, names the field to mark `@weak`, and fails tests on leaks. Value `struct`s carry zero header overhead, and `ByteArena`, `BufferPool`, and `SlotPool` (in `Library.Core.Memory`) handle preallocated and frame-scoped memory. Ordinary packages cannot touch raw pointers (`Address<T>` is limited to runtime packages).
- Checked rules and runtime contracts: `@closes` tracks linear resource cleanup across every exit path, `@exclusive` enforces unique ownership handover across threads, `@send` checks thread-safe closures and methods, `@realtime` forbids throws, heap or arena allocations, blocking calls, and unbounded loops (deferring destructors and `free` until leaving realtime code), `@ui` keeps blocking work off the UI thread, `@range` and `@proven` prove integer intervals and rewrite checked lookups to unchecked fast paths, and `@dataIndependentTiming` sets hardware DIT and clears registers and stack frames on exit for crypto code. Programs can also define custom effects and call-graph rules with `annotation @name;` and `@effect(forbids = [...]) annotation @rule;`. Preconditions (`@requires(...)`) and postconditions (`@ensures(...)`) are checked at runtime in every build profile, release included.
- First-class GPU shaders: mark functions `@gpu(compute)`, `@gpu(vertex)`, or `@gpu(pixel)` using plain value structs. The compiler checks GPU legality and CPU/GPU struct layouts at compile time and emits Metal (MSL), Vulkan (SPIR-V), Direct3D 12 (DXIL), CUDA (PTX), and WebGPU (WGSL). At runtime, `Library.GPU` includes native hardware backends for Metal (macOS, iOS, iPadOS), Vulkan (Linux, Android, Windows), Direct3D 12 (Windows), and CUDA compute (NVIDIA on Linux and Windows), plus a CPU `SoftwareBackend`. Web builds currently run on the CPU software backend because the native WebGPU runtime backend is not wired up yet.
- Native UI and standard library: `stdlib/`, `tools/`, and `engine/` contain no hand-written C, C++, Objective-C, Java, or JavaScript files. Pure-btrc packages cover `Core` (collections, compression, concurrency, JSON, TOML, reactive state, memory pools), `Commands` (universal undo/redo and CLI parsing), `Geometry`, `Fonts`, `System` (processes, files, signals, D-Bus, secrets), `Net` (TLS 1.3 with hybrid X25519MLKEM768, HTTP/1.1, HTTP/2, WebSocket, DNS), `Crypto`, `GPU`, `Audio` (DSP graph, WAV/FLAC/MP3 codecs, MIDI, CoreAudio/PipeWire/ALSA/WASAPI/AAudio/WebAudio devices), `Image` (PNG/JPEG/TIFF/QOI/RAW codecs, color spaces, ICC/EXIF), `ML` (tensors, autograd, GGUF/Safetensors, GPU kernels), `Hardware` (cross-platform HID/gamepad/USB/BLE abstractions, with Linux `hidraw`/`evdev`/`usbfs`/USB gadget/USB-IP/BlueZ HIDP, macOS IOKit, Windows WinHID/WinUSB, and Android USB host), `Game`, `Scripting` (a sandboxed bytecode VM for a small scripting language with `let`/`var`/`fn` and strict instruction, call-depth, memory, and time budgets), `UI`, and `Testing`. `Library.UI` binds directly to OS toolkits: AppKit on macOS, UIKit on iOS and iPadOS, Win32 by default with opt-in WinUI 3 (`useWinUI()`) on Windows, GTK 4/libadwaita by default with opt-in Qt 6 (`useQt()`) and D-Bus `StatusNotifierItem` trays on Linux, Material 3 styled Android Views on Android, and real DOM on Web, plus an opt-in drawn mode (`Library.UI.Drawn`) with 7 themes (`Cupertino`, `DesignDistrict`, `Dogpatch`, `MountainView`, `Redmond`, `SanJose`, `SoMa`).
- Declarative native bindings: `[[native.bindings]]` in `btrc.toml` reads real C and Objective-C headers, JVM `.class`/`.jar` files, and Web IDL declarations (generating `_Static_assert` layout checks for C and typed classes with `unique`, `counted`, or `borrowed` ownership, callbacks, Objective-C delegates, and COM sinks). For C++ (currently targeting Qt 6 / Itanium ABI classes via `spec/conventions/qt.btrd`) and WinRT `.winmd` metadata (`spec/conventions/winrt.btrd`), `btrc-build bind` pre-generates declaration files and wrapper classes once so normal builds need no C++ compiler or `.winmd` files. Web IDL bindings cover DOM and browser APIs in batched call queues, and do not yet support Web IDL dictionaries or promises.

## There is no free lunch

btrc trades some costs for those guarantees. If you disagree with a tradeoff, PRs are welcome (or use another language).

- Heap class instances carry a 16-byte ARC header and refcounting overhead. Single-thread non-atomic counts and borrowed-local elision remove most traffic; for millions of dense entities, use value `struct`s (zero header overhead) or `ByteArena`/`SlotPool`. Even 1 million heap objects (+16 MB) stays well below an embedded browser shell.
- Monomorphized generics trade a small amount of binary size for zero runtime dispatch overhead.
- Emitting C11 adds a front-end step before Clang, GCC, or `zig cc` builds native machine code, offset by the content-addressed incremental cache and parallel per-module compilation.
- The compiler engine is still Python (`btrcpy`) today; the self-hosted `btrcc` port is planned after the language and standard library finish settling.
- Some platform pieces are still incomplete: Web uses the CPU software GPU backend until Web IDL supports dictionaries and promises for WebGPU, and C++ header binding currently focuses on Qt 6 and Itanium ABI conventions (arbitrary template-heavy C++ libraries are not supported yet).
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
		Model model = Model(commands);
		View body = UI.column([
			UI.label(f"{model.celsius.text} °C is {model.fahrenheit} °F"),
			UI.slider(model.celsius),
		]);
		return [UI.window("Temperature", 480, 320).body(body)];
	});
}
```

That same code runs with AppKit on macOS, UIKit on iOS and iPadOS, Win32 (or WinUI 3 via `useWinUI()`) on Windows, GTK 4 (or Qt 6 via `useQt()`) on Linux, Android Views on Android, and real DOM on Web, or in drawn mode with a `DrawnTheme`.

### GPU compute

Mark a kernel `@gpu(compute)` and use plain value structs and buffers. The compiler checks layout and legality at compile time and emits MSL, SPIR-V, DXIL, PTX, or WGSL for the target:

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
