"""Safari in the iPhone's simulator, behind a part of the calls of `Browser` in web_chrome.py. Nothing drives it from outside: the page asks
the test's server for its next step, does it, and sends back what came of it. So a press here is an event that the page makes itself, and
keys, a screen reader and an input method aren't tested. The picture is that of the simulator, cut to the page."""

import base64
import http.server
import json
import queue
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from tests.devices import HOME, alone
from tests.devices.iphone import MODELS
from tests.web_chrome import Browser, BrowserError

# A page whose server is gone stops asking, since nobody closes its tab.
STEPS = """<script>(() => { let last = Promise.resolve();
const say = (...what) => last = last.then(() => fetch('say', { method: 'POST', body: JSON.stringify(what) })).catch(() => {});
for (const kind of ['log', 'warn', 'error']) { const own = console[kind]; console[kind] = (...given) => { own.apply(console, given); say(kind, given.join(' ')); }; }
addEventListener('error', (event) => say('error', event.message)); addEventListener('unhandledrejection', (event) => say('error', String(event.reason)));
(async () => { for (;;) { let step; try { step = await (await fetch('next')).json(); } catch { return; } if (!step) continue;
    try { say('answer', step[0], await (0, eval)(step[1]) ?? null, null); } catch (error) { say('answer', step[0], null, `${error}\n${error.stack}`); } } })(); })();</script>"""
# Finds the page in a picture of the whole screen by a mark in its corner.
CUT = """(async () => { const picture = await createImageBitmap(await (await fetch('picture')).blob()), scale = devicePixelRatio;
    const canvas = new OffscreenCanvas(picture.width, picture.height), context = canvas.getContext('2d'); context.drawImage(picture, 0, 0);
    const column = context.getImageData(2, 0, 1, picture.height).data; let top = 0;
    while (top < picture.height && !(column[top * 4] > 240 && column[top * 4 + 1] < 15 && column[top * 4 + 2] > 240)) top++;
    if (top == picture.height) return null;
    const cut = new OffscreenCanvas(innerWidth * scale, Math.min(innerHeight * scale, picture.height - top)); cut.getContext('2d').drawImage(picture, 0, -top);
    const bytes = new Uint8Array(await (await cut.convertToBlob({ type: 'image/png' })).arrayBuffer()); let text = '';
    for (let at = 0; at < bytes.length; at += 32768) text += String.fromCharCode(...bytes.subarray(at, at + 32768));
    return btoa(text); })()"""


class Safari(Browser):
    name = "Safari"
    device = "iphone"  # or `iphone27`

    def __init__(self, seconds: float = 60.0):
        super().__init__(seconds)
        self.phone, self.steps, self.said, self.seen = MODELS[self.device][0], queue.Queue(), queue.Queue(), b""
        self.server = None
        self.screen = alone(HOME / self.device / "screen")
        self.screen.__enter__()

    def close(self) -> None:
        if self.server:
            self.server.shutdown()
            self.server.server_close()
        self.screen.__exit__(None, None, None)
        self.owner.close()

    def open(self, folder: str | Path) -> None:
        """Opens the page in this folder. The page gets its steps before its program begins."""
        page = (Path(folder) / "index.html").read_text().replace("<script", STEPS + "<script", 1).encode()
        program = (Path(folder) / "program.wasm").read_bytes()

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(own) -> None:
                if own.path == "/next":
                    try:
                        step = self.steps.get(timeout=5)
                    except queue.Empty:
                        step = None
                    own.answer("application/json", json.dumps(step).encode())
                else:
                    own.answer(*{"/": ("text/html; charset=utf-8", page), "/program.wasm": ("application/wasm", program), "/picture": ("image/png", self.seen)}[own.path])

            def do_POST(own) -> None:
                self.said.put(json.loads(own.rfile.read(int(own.headers["Content-Length"]))))
                own.answer("text/plain", b"")

            def answer(own, kind: str, data: bytes) -> None:
                own.send_response(200)
                for name, value in (("Content-Type", kind), ("Content-Length", len(data)), ("Cache-Control", "no-store")):
                    own.send_header(name, str(value))
                own.end_headers()
                own.wfile.write(data)

            def log_message(self, *_given) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *_given: None  # a page that is gone ends its requests
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._simctl("openurl", self.phone, f"http://127.0.0.1:{self.server.server_address[1]}/")

    def _simctl(self, *words: str) -> None:
        done = subprocess.run(["/usr/bin/xcrun", "simctl", *words], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        if done.returncode != 0:
            raise BrowserError(f"simctl {words[0]}: {done.stderr}")

    def _take(self, until: float) -> bool:
        try:
            kind, *given = self.said.get(timeout=max(0.0, min(until, self.ends) - time.monotonic()))
        except queue.Empty:
            if time.monotonic() >= self.ends:
                raise BrowserError(f"Safari took too long. {self.told()}") from None
            return False
        if kind == "answer":
            self.answers[given[0]] = given[1:]
        else:
            (self.lines if kind == "log" else self.errors).append(given[0])
        return True

    def ask(self, expression: str):
        """What JavaScript in the page gives."""
        self.last += 1
        own = self.last
        self.steps.put([own, expression])
        while own not in self.answers:
            self._take(self.ends)
        value, error = self.answers.pop(own)
        if error:
            raise BrowserError(error)
        return value

    def screenshot(self) -> bytes:
        self.ask("""new Promise((done) => { const mark = document.createElement('i'); mark.id = 'mark'; mark.popover = 'manual';
            mark.style = 'position:fixed;inset:0 auto auto 0;width:3px;height:1px;margin:0;padding:0;border:0;background:#f0f'; document.body.append(mark); mark.showPopover();
            requestAnimationFrame(() => requestAnimationFrame(() => done(1))); })""")
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "screen.png"
            self._simctl("io", self.phone, "screenshot", "--type=png", str(file))
            self.seen = file.read_bytes()
        cut = self.ask(CUT)
        self.ask("document.getElementById('mark').remove()")
        if cut is None:
            raise BrowserError("the page isn't on the simulator's screen")
        return base64.b64decode(cut)

    def click(self, x: float, y: float, button: str = "left", by: str = "touch") -> None:
        """Sends the events of a press to what lies at this place."""
        self.ask(f"""(() => {{ const at = {{ clientX: {x}, clientY: {y}, bubbles: true, cancelable: true, composed: true, pointerId: 1, isPrimary: true, pointerType: {json.dumps(by)} }};
            const hit = document.elementFromPoint({x}, {y});
            hit.dispatchEvent(new PointerEvent('pointerdown', {{ ...at, buttons: 1 }})); hit.dispatchEvent(new PointerEvent('pointerup', at)); hit.click(); }})()""")
