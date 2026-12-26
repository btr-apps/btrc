"""Chrome without a window, which a test drives through the DevTools protocol: it opens a page that btrc has built, points, scrolls
and types in it as a person does, and takes pictures. Chrome gets a profile of its own, which goes away with it."""

import base64
import contextlib
import fcntl
import http.server
import json
import os
import select
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")
MAC = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def find_chrome() -> str | None:
    """The browser of this machine, or nothing."""
    return next(filter(None, map(shutil.which, NAMES)), MAC if Path(MAC).exists() else None)


def leb128(data: bytes, at: int) -> tuple[int, int]:
    """A number of a WebAssembly file, and where the next thing begins."""
    value = shift = 0
    while True:
        byte = data[at]
        value, shift, at = value | (byte & 127) << shift, shift + 7, at + 1
        if byte < 128:
            return value, at


def page_of(program: bytes) -> bytes:
    """The page that a program for the web brings with it, in its section `btrc.page`."""
    at, found = 8, b""
    while at < len(program):
        kind = program[at]
        size, at = leb128(program, at + 1)
        length, name = leb128(program, at)
        if kind == 0 and program[name:name + length] == b"btrc.page":
            found += program[name + length:at + size]
        at += size
    return found


def write_page(program: Path, folder: Path) -> None:
    """What a web server needs for a program: the page and the program itself."""
    folder.mkdir(parents=True, exist_ok=True)
    data = program.read_bytes()
    (folder / "program.wasm").write_bytes(data)
    (folder / "index.html").write_bytes(page_of(data))


class Server:
    """Serves a folder to this machine."""

    def __init__(self, folder: Path):
        class Handler(http.server.SimpleHTTPRequestHandler):
            extensions_map = {".html": "text/html; charset=utf-8", ".wasm": "application/wasm", "": "text/plain"}

            def __init__(self, *given):
                super().__init__(*given, directory=str(folder))

            def end_headers(self):
                # Or Chrome shows a page again that the test has changed, and a page waits until a busy disk has written its cache.
                self.send_header("Cache-Control", "no-store")
                super().end_headers()

            def log_message(self, *_given):
                pass

        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.http.shutdown()
        self.http.server_close()


def remove_left(folder: Path) -> None:
    """Removes the profiles of runs that something ended from outside: nobody holds the lock of their `owner` any more."""
    for each in folder.glob("btrc-chrome-*/owner"):
        with contextlib.suppress(OSError), open(each, "rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(each.parent, ignore_errors=True)


class ChromeError(Exception):
    pass


class Chrome:
    """One browser with one page. `lines` has what the page has written to its console, and `errors` what of it are errors."""

    def __init__(self, width: int = 1000, height: int = 700, scale: float = 1.0, seconds: float = 60.0, *flags: str):
        program = find_chrome()
        if program is None:
            raise ChromeError("there is no Chrome")
        self.home = tempfile.mkdtemp(prefix="btrc-chrome-", dir=os.environ.get("BTRC_CHROME_HOME"))
        remove_left(Path(self.home).parent)
        self.owner = open(Path(self.home) / "new", "wb")  # noqa: SIM115 - it stays locked for as long as this process runs
        fcntl.flock(self.owner, fcntl.LOCK_EX)
        os.rename(self.owner.name, Path(self.home) / "owner")  # only now, so that nobody finds it without its lock
        self.ends = time.monotonic() + seconds
        self.lines, self.errors, self.events, self.answers, self.last, self.rest = [], [], [], {}, 0, b""
        to_read, self.to = os.pipe()
        self.of, to_write = os.pipe()
        # Chrome reads the protocol from its file 3 and writes it to its file 4.
        with open(Path(self.home) / "stderr", "wb") as errors:
            self.process = subprocess.Popen(
                ["/bin/sh", "-c", f'exec "$@" 3<&{to_read} 4>&{to_write}', "sh", program, "--headless=new",
                 "--remote-debugging-pipe", f"--user-data-dir={self.home}", "--no-first-run", "--no-default-browser-check",
                 "--disable-extensions", "--disable-background-networking", "--disable-component-update", "--mute-audio",
                 f"--window-size={width},{height}", *flags, "about:blank"],
                pass_fds=(to_read, to_write), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors)
        os.close(to_read)
        os.close(to_write)
        self.session = ""
        target = next(each for each in self.send("Target.getTargets")["targetInfos"] if each["type"] == "page")
        self.session = self.send("Target.attachToTarget", targetId=target["targetId"], flatten=True)["sessionId"]
        for domain in ("Page", "Runtime", "Log"):
            self.send(f"{domain}.enable")
        self.resize(width, height, scale)

    def __enter__(self) -> "Chrome":
        return self

    def __exit__(self, *_error) -> None:
        self.close()

    def close(self) -> None:
        self.process.kill()
        self.process.wait()
        os.close(self.to)
        os.close(self.of)
        self.owner.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def _take(self, until: float) -> bool:
        """Reads what Chrome has said, and returns whether that was something."""
        left = min(until, self.ends) - time.monotonic()
        if not select.select([self.of], [], [], max(0.0, left))[0]:
            if time.monotonic() >= self.ends:
                raise ChromeError("Chrome took too long. " + self.told())
            return False
        data = os.read(self.of, 1 << 20)
        if not data:
            raise ChromeError("Chrome has ended. " + self.told())
        *whole, self.rest = (self.rest + data).split(b"\0")
        for each in map(json.loads, whole):
            if "id" in each:
                self.answers[each["id"]] = each
                continue
            self.events.append(each)
            what, given = each["method"], each["params"]
            if what == "Runtime.consoleAPICalled":
                text = " ".join(str(one.get("value", one.get("description", ""))) for one in given["args"])
                (self.errors if given["type"] in ("error", "warning") else self.lines).append(text)
            elif what == "Runtime.exceptionThrown":
                told = given["exceptionDetails"]
                self.errors.append(told.get("exception", {}).get("description", told["text"]))
            elif what == "Log.entryAdded" and given["entry"]["level"] == "error":
                self.errors.append(given["entry"]["text"] + " " + given["entry"].get("url", ""))
        return True

    def told(self) -> str:
        return f"lines: {self.lines[-20:]}, errors: {self.errors[-20:]}"

    def send(self, method: str, **params) -> dict:
        """Asks Chrome for something, and returns its answer."""
        self.last += 1
        own = self.last
        message = {"id": own, "method": method, "params": params}
        if self.session and not method.startswith(("Target.", "Browser.")):
            message["sessionId"] = self.session
        os.write(self.to, json.dumps(message).encode() + b"\0")
        while own not in self.answers:
            self._take(self.ends)
        answer = self.answers.pop(own)
        if "error" in answer:
            raise ChromeError(f"{method}: {answer['error']['message']}")
        return answer["result"]

    def wait(self, seconds: float) -> None:
        """Lets the page go on for a while."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            self._take(until)

    def wait_lines(self, count: int) -> None:
        """Waits until the page has printed this many lines, or has told an error."""
        while len(self.lines) < count and not self.errors:
            self._take(self.ends)

    def wait_for(self, expression: str, seconds: float = 20.0):
        """Waits until JavaScript in the page gives something true, and returns it."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            if found := self.ask(expression):
                return found
            self.wait(0.02)
        raise ChromeError(f"it never became true: {expression}. {self.told()}")

    def open(self, url: str) -> None:
        self.send("Page.navigate", url=url)

    def ask(self, expression: str):
        """What JavaScript in the page gives."""
        answer = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if told := answer.get("exceptionDetails"):
            raise ChromeError(told.get("exception", {}).get("description", told["text"]))
        if answer["result"].get("subtype") == "node":
            raise ChromeError(f"an element can't come out of the page, only something about it: {expression}")
        return answer["result"].get("value")

    def resize(self, width: int, height: int, scale: float = 1.0) -> None:
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale, mobile=False)

    def prefer(self, **features: str) -> None:
        """Sets media features, such as `prefers_color_scheme="dark"`."""
        self.send("Emulation.setEmulatedMedia", features=[
            {"name": name.replace("_", "-"), "value": value} for name, value in features.items()])

    def picture(self, path: Path) -> None:
        path.write_bytes(base64.b64decode(self.send("Page.captureScreenshot", format="png")["data"]))

    def contrasts(self) -> dict[str, float]:
        """How well each text that shows can be read: the most contrast that a pixel has with the color that most pixels around it have.
        A text of a control that can't be used isn't looked at."""
        data = self.send("Page.captureScreenshot", format="png")["data"]
        return self.ask("""(async () => {
            const picture = await createImageBitmap(await (await fetch('data:image/png;base64,""" + data + """')).blob());
            const context = new OffscreenCanvas(picture.width, picture.height).getContext('2d'), scale = picture.width / innerWidth, found = {};
            context.drawImage(picture, 0, 0);
            const part = (value) => value <= 10 ? value / 255 / 12.92 : ((value / 255 + 0.055) / 1.055) ** 2.4;
            const light = (color) => 0.2126 * part(color >> 16) + 0.7152 * part(color >> 8 & 255) + 0.0722 * part(color & 255);
            const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), range = document.createRange();
            for (let text; text = texts.nextNode();) {
                const over = text.parentElement;
                if (!text.data.trim() || !over.checkVisibility({ visibilityProperty: true, opacityProperty: true }) || over.closest(':disabled, script, style, option')) continue;
                range.selectNodeContents(text);
                const { x, y, width, height } = range.getBoundingClientRect(), top = document.elementFromPoint(x + width / 2, y + height / 2);
                if (width < 1 || !top || !top.contains(over) && !over.parentElement.contains(top)) continue;
                const { data } = context.getImageData(x * scale, y * scale, Math.ceil(width * scale), Math.ceil(height * scale)), counts = new Map();
                for (let i = 0; i < data.length; i += 4) {
                    const color = data[i] << 16 | data[i + 1] << 8 | data[i + 2];
                    counts.set(color, (counts.get(color) ?? 0) + 1);
                }
                const ground = light([...counts].reduce((most, each) => each[1] > most[1] ? each : most)[0]);
                const most = Math.max(...[...counts.keys()].map((color) => { const own = light(color); return (Math.max(own, ground) + 0.05) / (Math.min(own, ground) + 0.05); }));
                found[text.data.trim()] = Math.min(most, found[text.data.trim()] ?? 21);
            }
            return found;
        })()""")

    def pointer(self, kind: str, x: float, y: float, **more) -> None:
        self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        self.pointer("mouseMoved", x, y)
        self.pointer("mousePressed", x, y, button=button, clickCount=count)
        self.pointer("mouseReleased", x, y, button=button, clickCount=count)

    def drag(self, x: float, y: float, to_x: float, to_y: float, steps: int = 8) -> None:
        self.pointer("mouseMoved", x, y)
        self.pointer("mousePressed", x, y, button="left", clickCount=1)
        for at in range(1, steps + 1):
            self.pointer("mouseMoved", x + (to_x - x) * at / steps, y + (to_y - y) * at / steps, button="left", buttons=1)
        self.pointer("mouseReleased", to_x, to_y, button="left", clickCount=1)

    def wheel(self, x: float, y: float, down: float, across: float = 0.0) -> None:
        self.pointer("mouseWheel", x, y, deltaX=across, deltaY=down)

    def key(self, key: str, code: str = "", number: int = 0, text: str = "", modifiers: int = 0) -> None:
        """Presses a key. `modifiers` adds up 1 for Alt, 2 for Control, 4 for Meta and 8 for Shift."""
        given = {"key": key, "code": code or key, "windowsVirtualKeyCode": number, "modifiers": modifiers}
        self.send("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", **given, **({"text": text} if text else {}))
        self.send("Input.dispatchKeyEvent", type="keyUp", **given)

    def type(self, text: str) -> None:
        for each in text:
            self.key(each, text=each)

    def center(self, selector: str) -> tuple[float, float]:
        """The middle of the first element that `selector` finds, where a person can press it."""
        return self.middle(f"document.querySelector({json.dumps(selector)})", selector)

    def middle(self, element: str, name: str, seconds: float = 20.0) -> tuple[float, float]:
        """The middle of what the JavaScript `element` gives, as soon as the page has it and nothing else lies over that point. Without this
        a test could press a control that nobody sees, or another one, and not notice."""
        until = time.monotonic() + seconds
        while True:
            found = self.ask(f"""(() => {{ const each = {element}; if (!each) return 'the page has none';
                const place = each.getBoundingClientRect(), x = place.x + place.width / 2, y = place.y + place.height / 2;
                const top = document.elementFromPoint(x, y); if (each.contains(top)) return [x, y];
                return `at ${{x}}, ${{y}} lies ${{top ? top.cloneNode(false).outerHTML + ' ' + (top.innerText ?? '').slice(0, 60) : 'nothing of the page'}}`; }})()""")
            if isinstance(found, list):
                return tuple(found)
            if time.monotonic() > until:
                raise ChromeError(f"nobody can press {name}: {found}. {self.told()}")
            self.wait(0.02)
