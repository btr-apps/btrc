"""A browser without a window, which a test drives: it opens a page that btrc has built, points, scrolls and types in it as a person
does, and takes pictures. `Browser` has what is the same for all of them, `Chrome` here speaks the DevTools protocol, and `Firefox` in
web_firefox.py speaks WebDriver BiDi. Each gets a profile of its own, which goes away with it."""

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
from collections.abc import Callable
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


def sections_of(program: bytes, wanted: bytes) -> bytes:
    """What the sections of a WebAssembly file with this name have."""
    at, found = 8, b""
    while at < len(program):
        kind = program[at]
        size, at = leb128(program, at + 1)
        length, name = leb128(program, at)
        if kind == 0 and program[name:name + length] == wanted:
            found += program[name + length:at + size]
        at += size
    return found


def pieces_of(program: bytes) -> list[tuple[bytes, bytes]]:
    """What the parts of a program add to its page: each piece, and the text of the plain page that it belongs behind."""
    return [tuple(each.split(b"/*add*/")) for each in sections_of(program, b"btrc.page.more").split(b"/*after*/")[1:]]


def page_of(program: bytes) -> bytes:
    """The page that a program for the web brings with it, as `btrc-build bundle` writes it."""
    plain, whole, done = sections_of(program, b"btrc.page"), b"", 0
    for place, piece in sorted((plain.index(before) + len(before), piece) for before, piece in pieces_of(program)):
        whole, done = whole + plain[done:place] + piece, place
    return whole + plain[done:]


def write_page(program: Path, folder: Path) -> None:
    """What a web server needs for a program: the page and the program itself."""
    folder.mkdir(parents=True, exist_ok=True)
    data = program.read_bytes()
    (folder / "program.wasm").write_bytes(data)
    (folder / "index.html").write_bytes(page_of(data))


class Server:
    """Serves a folder to this machine. A program with threads runs only in a page that is `isolated` from others."""

    def __init__(self, folder: Path, isolated: bool = False):
        class Handler(http.server.SimpleHTTPRequestHandler):
            extensions_map = {".html": "text/html; charset=utf-8", ".wasm": "application/wasm", "": "text/plain"}

            def __init__(self, *given):
                super().__init__(*given, directory=str(folder))

            def end_headers(self):
                # Or Chrome shows a page again that the test has changed, and a page waits until a busy disk has written its cache.
                self.send_header("Cache-Control", "no-store")
                if isolated:
                    self.send_header("Cross-Origin-Opener-Policy", "same-origin")
                    self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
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
    for each in folder.glob("btrc-*/owner"):
        with contextlib.suppress(OSError), open(each, "rb") as owner:
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(each.parent, ignore_errors=True)


class BrowserError(Exception):
    pass


class Browser:
    """One browser with one page. `lines` has what the page has written to its console, and `errors` what of it are errors."""

    name = ""

    def __init__(self, seconds: float):
        self.home = tempfile.mkdtemp(prefix=f"btrc-{self.name.lower()}-", dir=os.environ.get("BTRC_CHROME_HOME"))
        remove_left(Path(self.home).parent)
        self.owner = open(Path(self.home) / "new", "wb")  # noqa: SIM115 - it stays locked for as long as this process runs
        fcntl.flock(self.owner, fcntl.LOCK_EX)
        os.rename(self.owner.name, Path(self.home) / "owner")  # only now, so that nobody finds it without its lock
        self.ends = time.monotonic() + seconds
        self.lines, self.errors, self.events, self.answers, self.last, self.rest = [], [], [], {}, 0, b""

    def __enter__(self) -> "Browser":
        return self

    def __exit__(self, *_error) -> None:
        self.close()

    def _take(self, until: float) -> bool:
        """Reads what the browser has said, and returns whether that was something."""
        left = min(until, self.ends) - time.monotonic()
        if not select.select([self.of], [], [], max(0.0, left))[0]:
            if time.monotonic() >= self.ends:
                raise BrowserError(f"{self.name} took too long. {self.told()}")
            return False
        data = os.read(self.of, 1 << 20)
        if not data:
            raise BrowserError(f"{self.name} has ended. {self.told()}")
        self._hear(data)
        return True

    def told(self) -> str:
        return f"lines: {self.lines[-20:]}, errors: {self.errors[-20:]}"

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
        raise BrowserError(f"it never became true: {expression}. {self.told()}")

    def picture(self, path: Path) -> None:
        path.write_bytes(self.screenshot())

    def contrasts(self) -> dict[str, float]:
        """How well each text that shows can be read: the most contrast that a pixel has with the color that most pixels around it have.
        A text of a control that can't be used isn't looked at."""
        data = base64.b64encode(self.screenshot()).decode()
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
                raise BrowserError(f"nobody can press {name}: {found}. {self.told()}")
            self.wait(0.02)

class Chrome(Browser):
    name = "Chrome"
    # What it starts with so that a page has a microphone which isn't there and beeps once a second, or may not have one.
    MICROPHONE = {"allowed": ("--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"),
                  "refused": ("--use-fake-device-for-media-stream", "--deny-permission-prompts")}

    def __init__(self, width: int = 1000, height: int = 700, scale: float = 1.0, seconds: float = 60.0, *flags: str):
        program = find_chrome()
        if program is None:
            raise BrowserError("there is no Chrome")
        super().__init__(seconds)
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

    def close(self) -> None:
        self.process.kill()
        self.process.wait()
        os.close(self.to)
        os.close(self.of)
        self.owner.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def _hear(self, data: bytes) -> None:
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
            raise BrowserError(f"{method}: {answer['error']['message']}")
        return answer["result"]

    def before(self, script: str) -> None:
        """Runs this JavaScript in each page from now on, before any of its own."""
        self.send("Page.addScriptToEvaluateOnNewDocument", source=script)

    def open(self, url: str) -> None:
        self.send("Page.navigate", url=url)

    def ask(self, expression: str):
        """What JavaScript in the page gives."""
        answer = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        if told := answer.get("exceptionDetails"):
            raise BrowserError(told.get("exception", {}).get("description", told["text"]))
        if answer["result"].get("subtype") == "node":
            raise BrowserError(f"an element can't come out of the page, only something about it: {expression}")
        return answer["result"].get("value")

    def resize(self, width: int, height: int, scale: float = 1.0) -> None:
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale, mobile=False)

    def prefer(self, **features: str) -> None:
        """Sets media features, such as `prefers_color_scheme="dark"`."""
        self.send("Emulation.setEmulatedMedia", features=[
            {"name": name.replace("_", "-"), "value": value} for name, value in features.items()])

    def screenshot(self) -> bytes:
        return base64.b64decode(self.send("Page.captureScreenshot", format="png")["data"])

    def pointer(self, kind: str, x: float, y: float, **more) -> None:
        self.send("Input.dispatchMouseEvent", type=kind, x=x, y=y, **more)

    def click(self, x: float, y: float, button: str = "left", by: str = "mouse") -> None:
        """Presses at this place with a mouse or a pen."""
        self.pointer("mouseMoved", x, y, pointerType=by)
        self.pointer("mousePressed", x, y, pointerType=by, button=button, clickCount=1)
        self.pointer("mouseReleased", x, y, pointerType=by, button=button, clickCount=1)

    def drag(self, x: float, y: float, to_x: float, to_y: float, steps: int = 8, button: str = "left") -> None:
        self.pointer("mouseMoved", x, y)
        self.pointer("mousePressed", x, y, button=button, clickCount=1)
        for at in range(1, steps + 1):
            self.pointer("mouseMoved", x + (to_x - x) * at / steps, y + (to_y - y) * at / steps, button=button, buttons=1 if button == "left" else 2)
        self.pointer("mouseReleased", to_x, to_y, button=button, clickCount=1)

    def wheel(self, x: float, y: float, down: float, across: float = 0.0) -> None:
        self.pointer("mouseWheel", x, y, deltaX=across, deltaY=down)

    def key(self, key: str, code: str = "", number: int = 0, text: str = "", modifiers: int = 0) -> None:
        """Presses a key. `modifiers` adds up 1 for Alt, 2 for Control, 4 for Meta and 8 for Shift."""
        given = {"key": key, "code": code or key, "windowsVirtualKeyCode": number, "modifiers": modifiers}
        self.send("Input.dispatchKeyEvent", type="keyDown" if text else "rawKeyDown", **given, **({"text": text} if text else {}))
        self.send("Input.dispatchKeyEvent", type="keyUp", **given)

    def touch(self, *places: tuple[float, float]) -> None:
        """Puts a finger on the first place, moves it over the others, and lifts it."""
        for number, (x, y) in enumerate(places):
            self.send("Input.dispatchTouchEvent", type="touchMove" if number else "touchStart", touchPoints=[{"x": x, "y": y}])
        self.send("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])

    def take_fingers(self) -> None:
        """Has a screen for fingers from now on."""
        self.send("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=1)

    def be_phone(self, width: int, height: int, scale: float) -> None:
        self.send("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=scale, mobile=True)
        self.take_fingers()

    def take_keys(self) -> None:
        """Gives the page the keys, which nobody does for a browser without a window."""
        self.send("Emulation.setFocusEmulationEnabled", enabled=True)

    def reload_as(self, agent: str) -> None:
        """Loads the page again for a browser that calls itself `agent`."""
        self.send("Emulation.setUserAgentOverride", userAgent=agent)
        self.send("Page.reload")

    def compose(self, text: str) -> None:
        """Has an input method show `text` in the field, which isn't done yet."""
        self.send("Input.imeSetComposition", text=text, selectionStart=len(text), selectionEnd=len(text))

    def commit(self, text: str) -> None:
        """Ends what `compose` began, with `text`."""
        self.send("Input.insertText", text=text)

    def readings(self) -> list[tuple[str, str, object]]:
        """What a screen reader finds, in its order: the role, the name, and what the browser calls the thing itself."""
        self.send("Accessibility.enable")
        nodes = {each["nodeId"]: each for each in self.send("Accessibility.getFullAXTree")["nodes"]}
        found, left = [], [next(iter(nodes))]
        while left:
            each = nodes.get(left.pop())
            if each is None:
                continue
            if not each["ignored"]:
                found.append((each["role"]["value"], each.get("name", {}).get("value", ""), each["nodeId"]))
            left.extend(reversed(each.get("childIds", [])))
        return found

    def with_chooser(self, opens: Callable[[], None], file: Path | None) -> None:
        """Does `opens`, which has the browser ask for a file, and chooses this one, or none."""
        self.send("Page.setInterceptFileChooserDialog", enabled=True, **({} if file else {"cancel": True}))
        before = len(self.events)
        opens()
        if file:
            while not (asked := [each["params"] for each in self.events[before:] if each["method"] == "Page.fileChooserOpened"]):
                self._take(self.ends)
            self.send("DOM.setFileInputFiles", files=[str(file)], backendNodeId=asked[0]["backendNodeId"])

    def pages(self) -> list[str]:
        """The address of each page that the browser has open."""
        return [each["url"] for each in self.send("Target.getTargets")["targetInfos"] if each["type"] == "page"]

    def show(self) -> None:
        """Puts this page before the others."""
        self.send("Page.bringToFront")
