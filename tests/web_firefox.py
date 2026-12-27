"""Firefox without a window, behind the calls of `Browser` in web_chrome.py. It listens to WebDriver BiDi on a web socket of this computer.

What BiDi doesn't have, a script in the browser itself does: more contrast and less motion, an input method, a finger's screen, and what
a screen reader finds. Firefox takes such scripts only because it was started with `MOZ_REMOTE_ALLOW_SYSTEM_ACCESS`, and only this test's own Firefox is, which has a profile of its own."""

import base64
import json
import os
import shutil
import signal
import socket
import struct
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from tests.web_chrome import Browser, BrowserError

# A new profile asks and fetches nothing. `focusmanager.testmode` gives the page the keys, though nobody looks at it.
PREFERENCES = {
    "app.normandy.enabled": False, "app.update.disabledForTesting": True, "browser.aboutwelcome.enabled": False, "browser.shell.checkDefaultBrowser": False,
    "browser.startup.homepage_override.mstone": "ignore", "browser.startup.page": 0, "browser.safebrowsing.update.enabled": False,
    "datareporting.policy.dataSubmissionEnabled": False, "datareporting.healthreport.uploadEnabled": False, "extensions.update.enabled": False,
    "focusmanager.testmode": True, "media.volume_scale": "0.0", "network.captive-portal-service.enabled": False, "network.connectivity-service.enabled": False,
    "services.settings.server": "data:,#remote-settings-dummy/v1", "termsofuse.bypassNotification": True, "toolkit.telemetry.enabled": False,
}
# The names of keys in WebDriver, for those that write nothing.
KEYS = {"Enter": "\ue007", "Tab": "\ue004", "Escape": "\ue00c", "Backspace": "\ue003", "Delete": "\ue017", "End": "\ue010", "Home": "\ue011",
        "PageUp": "\ue00e", "PageDown": "\ue00f", "ArrowLeft": "\ue012", "ArrowUp": "\ue013", "ArrowRight": "\ue014", "ArrowDown": "\ue015"}
HELD = {1: "\ue00a", 2: "\ue009", 4: "\ue03d", 8: "\ue008"}  # Alt, Control, Meta and Shift
BUTTONS = {"left": 0, "middle": 1, "right": 2}
# What Firefox calls a role, where the name in ARIA is another.
ROLES = {"pushbutton": "button", "toggle button": "button", "tree item": "treeitem", "outlineitem": "treeitem", "combobox option": "option", "listbox option": "option",
         "entry": "textbox", "check button": "checkbox"}


def find_firefox() -> str | None:
    """The Firefox that `BTRC_FIREFOX` names, or that of this machine, or nothing."""
    return os.environ.get("BTRC_FIREFOX") or shutil.which("firefox")


class Socket:
    """The program's end of a web socket (RFC 6455), for texts."""

    def __init__(self, port: int, path: str):
        self.socket = socket.create_connection(("127.0.0.1", port), 30)
        self.socket.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                            f"Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        self.rest, self.text = b"", b""
        while b"\r\n\r\n" not in self.rest:
            if not (data := self.socket.recv(4096)):
                raise BrowserError("Firefox closed its web socket")
            self.rest += data
        head, _, self.rest = self.rest.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise BrowserError(f"Firefox takes no web socket: {head.decode()}")
        self.socket.settimeout(None)

    def send(self, text: str, kind: int = 1) -> None:
        data, mask = text.encode(), os.urandom(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data)) if len(data) < 65536 else b"\xff" + struct.pack(">Q", len(data))
        key = (mask * (len(data) // 4 + 1))[:len(data)]
        self.socket.sendall(bytes([0x80 | kind]) + size + mask + (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(len(data), "big"))

    def hear(self, data: bytes) -> list[str]:
        """The texts that are complete with these bytes."""
        self.rest += data
        whole = []
        while len(self.rest) >= 2:
            short, at = self.rest[1] & 127, 2
            if short >= 126:
                at = 4 if short == 126 else 10
                if len(self.rest) < at:
                    break
                short = int.from_bytes(self.rest[2:at], "big")
            if len(self.rest) < at + short:
                break
            first, piece, self.rest = self.rest[0], self.rest[at:at + short], self.rest[at + short:]
            if first & 15 == 9:
                self.send(piece.decode(), 10)
            elif first & 15 < 3:
                self.text += piece
                if first & 128:
                    whole.append(self.text.decode())
                    self.text = b""
        return whole


class Firefox(Browser):
    name = "Firefox"
    # The preferences that it starts with so that a page has a microphone which isn't there and hums, or may not have one.
    MICROPHONE = {"allowed": (("media.navigator.streams.fake", True), ("media.navigator.permission.disabled", True)),
                  "refused": (("media.navigator.streams.fake", True), ("permissions.default.microphone", 2))}

    def __init__(self, width: int = 1000, height: int = 700, scale: float = 1.0, seconds: float = 60.0, *preferences: tuple[str, object]):
        program = find_firefox()
        if program is None:
            raise BrowserError("there is no Firefox")
        super().__init__(seconds)
        profile = Path(self.home) / "profile"
        profile.mkdir()
        (profile / "user.js").write_text("".join(f"user_pref({json.dumps(name)}, {json.dumps(value)});\n" for name, value in (*PREFERENCES.items(), *preferences)))
        self.socket = None
        with open(Path(self.home) / "stderr", "wb") as errors:
            self.process = subprocess.Popen(
                [program, "--headless", "--no-remote", "--profile", str(profile), "--remote-debugging-port", "0", "about:blank"],
                env={**os.environ, "HOME": self.home, "MOZ_CRASHREPORTER_DISABLE": "1", "MOZ_REMOTE_ALLOW_SYSTEM_ACCESS": "1"}, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors)
        try:
            self._connect(profile / "WebDriverBiDiServer.json")
            self.resize(width, height, scale)
        except BaseException:
            self.close()
            raise

    def _connect(self, place: Path) -> None:
        """Firefox writes down its port as soon as it listens."""
        while not place.exists() or not place.read_text().endswith("}"):
            if self.process.poll() is not None or time.monotonic() > self.ends:
                raise BrowserError("Firefox doesn't listen: " + (Path(self.home) / "stderr").read_text(errors="replace")[-2000:])
            time.sleep(0.05)
        self.socket = Socket(json.loads(place.read_text())["ws_port"], "/session")
        self.of = self.socket.socket.fileno()
        self.send("session.new", capabilities={"alwaysMatch": {"unhandledPromptBehavior": {"default": "ignore", "file": "ignore"}}})
        self.send("session.subscribe", events=["log.entryAdded", "input.fileDialogOpened"])
        self.page = self.send("browsingContext.getTree")["contexts"][0]["context"]
        self.window = self.send("browsingContext.getTree", **{"moz:scope": "chrome"})["contexts"][0]["context"]

    def close(self) -> None:
        # The processes of its pages are in the session that began with it.
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.process.wait()
        if self.socket:
            self.socket.socket.close()
        self.owner.close()
        shutil.rmtree(self.home, ignore_errors=True)

    def _hear(self, data: bytes) -> None:
        for each in map(json.loads, self.socket.hear(data)):
            if each["type"] != "event":
                self.answers[each["id"]] = each
                continue
            self.events.append(each)
            if each["method"] == "log.entryAdded" and each["params"]["source"].get("context") == self.page:
                told = each["params"]
                (self.errors if told["level"] in ("error", "warn") else self.lines).append(told["text"] or "")

    def send(self, method: str, **params) -> dict:
        """Asks Firefox for something, and returns its answer."""
        self.last += 1
        own = self.last
        self.socket.send(json.dumps({"id": own, "method": method, "params": params}))
        while own not in self.answers:
            self._take(self.ends)
        answer = self.answers.pop(own)
        if answer["type"] == "error":
            raise BrowserError(f"{method}: {answer['error']}: {answer['message']}")
        return answer["result"]

    def _run(self, context: str, expression: str):
        answer = self.send("script.evaluate", target={"context": context}, awaitPromise=True, resultOwnership="none",
                           expression=f"(async () => JSON.stringify(await (0, eval)({json.dumps(expression)})))()")
        if answer["type"] == "exception":
            raise BrowserError(answer["exceptionDetails"]["text"])
        return json.loads(answer["result"]["value"]) if "value" in answer["result"] else None

    def ask(self, expression: str):
        """What JavaScript in the page gives."""
        return self._run(self.page, expression)

    def _inside(self, script: str):
        """What a script in the browser itself gives. `page` is there what the browser has of the page."""
        return self._run(self.window, f"(async () => {{ const page = gBrowser.selectedBrowser.browsingContext; {script} }})()")

    def _set(self, **preferences) -> None:
        """Sets preferences, with a `__` in their names for each point."""
        self._inside("".join(f"Services.prefs.{'setBoolPref' if isinstance(value, bool) else 'setIntPref'}({json.dumps(name.replace('__', '.'))}, {json.dumps(value)});"
                             for name, value in preferences.items()))

    def before(self, script: str) -> None:
        """Runs this JavaScript in each page from now on, before any of its own."""
        self.send("script.addPreloadScript", functionDeclaration=f"() => {{ {script} }}", contexts=[self.page])

    def open(self, url: str) -> None:
        self.send("browsingContext.navigate", context=self.page, url=url, wait="none")

    def resize(self, width: int, height: int, scale: float = 1.0) -> None:
        self.send("browsingContext.setViewport", context=self.page, viewport={"width": width, "height": height}, devicePixelRatio=scale)

    def prefer(self, **features: str) -> None:
        """Sets media features, such as `prefers_color_scheme="dark"`."""
        self._inside(f"page.prefersColorSchemeOverride = {json.dumps(features.get('prefers_color_scheme', 'none'))};"
                     f"page.forcedColorsOverride = {json.dumps(features.get('forced_colors', 'none'))};")
        self._set(ui__prefersReducedMotion=int(features.get("prefers_reduced_motion") == "reduce"), ui__useAccessibilityTheme=int(features.get("prefers_contrast") == "more"))

    def screenshot(self) -> bytes:
        return base64.b64decode(self.send("browsingContext.captureScreenshot", context=self.page, origin="viewport")["data"])

    def _perform(self, *sources: dict) -> None:
        self.send("input.performActions", context=self.page, actions=list(sources))

    def _point(self, by: str, *actions: dict) -> None:
        self._perform({"type": "pointer", "id": by, "parameters": {"pointerType": by}, "actions": list(actions)})

    def click(self, x: float, y: float, button: str = "left", by: str = "mouse") -> None:
        """Presses at this place with a mouse or a pen. BiDi has no pen yet, so the window that nobody sees makes its events."""
        if by == "pen":
            self._inside(f"""const box = gBrowser.selectedBrowser.getBoundingClientRect();
                for (const kind of ["mousemove", "mousedown", "mouseup"]) {{
                    const isDown = Number(kind === "mousedown"), pen = {{ button: 0, clickCount: 1, buttons: isDown, inputSource: 2, pointerId: 3, pressure: isDown / 2 }};
                    window.synthesizeMouseEvent(kind, box.x + {x}, box.y + {y}, pen, {{ isDOMEventSynthesized: false, isWidgetEventSynthesized: false }});
                }}""")
            return
        self._point(by, {"type": "pointerMove", "x": x, "y": y}, {"type": "pointerDown", "button": BUTTONS[button]}, {"type": "pointerUp", "button": BUTTONS[button]})

    def drag(self, x: float, y: float, to_x: float, to_y: float, steps: int = 8, button: str = "left") -> None:
        self._point("mouse", {"type": "pointerMove", "x": x, "y": y}, {"type": "pointerDown", "button": BUTTONS[button]},
                    *({"type": "pointerMove", "x": x + (to_x - x) * at / steps, "y": y + (to_y - y) * at / steps} for at in range(1, steps + 1)), {"type": "pointerUp", "button": BUTTONS[button]})

    def wheel(self, x: float, y: float, down: float, across: float = 0.0) -> None:
        self._perform({"type": "wheel", "id": "wheel", "actions": [{"type": "scroll", "x": int(x), "y": int(y), "deltaX": int(across), "deltaY": int(down)}]})

    def key(self, key: str, code: str = "", number: int = 0, text: str = "", modifiers: int = 0) -> None:
        """Presses a key. `modifiers` adds up 1 for Alt, 2 for Control, 4 for Meta and 8 for Shift."""
        held = [name for bit, name in HELD.items() if modifiers & bit]
        self._perform({"type": "key", "id": "keys", "actions": [
            *({"type": "keyDown", "value": name} for name in held), {"type": "keyDown", "value": KEYS.get(key, key)},
            {"type": "keyUp", "value": KEYS.get(key, key)}, *({"type": "keyUp", "value": name} for name in reversed(held))]})

    def touch(self, *places: tuple[float, float]) -> None:
        """Puts a finger on the first place, moves it over the others, and lifts it. The window that nobody sees gets the touch. One of
        BiDi's only gives the page events, and scrolls nothing."""
        self._inside(f"""const box = gBrowser.selectedBrowser.getBoundingClientRect(), scale = window.devicePixelRatio, places = {json.dumps(places)};
            const touch = (kind, [x, y]) => window.windowUtils.sendNativeTouchPoint(1, kind, (window.mozInnerScreenX + box.x + x) * scale, (window.mozInnerScreenY + box.y + y) * scale, 1, 90);
            for (const place of places) {{ touch(window.windowUtils.TOUCH_CONTACT, place); await new Promise((done) => setTimeout(done, 16)); }}
            touch(window.windowUtils.TOUCH_REMOVE, places.at(-1));""")

    def take_fingers(self) -> None:
        """Has a screen for fingers from now on."""
        self._set(ui__primaryPointerCapabilities=1, ui__allPointerCapabilities=1, dom__maxtouchpoints__testing__value=1, dom__w3c_touch_events__enabled=1)

    def be_phone(self, width: int, height: int, scale: float) -> None:
        self.resize(width, height, scale)
        self.take_fingers()

    def take_keys(self) -> None:
        """Gives the page the keys. `focusmanager.testmode` has given them to the window, though nobody looks at it."""
        self._inside("gBrowser.selectedBrowser.focus();")

    def reload_as(self, agent: str) -> None:
        """Loads the page again for a browser that calls itself `agent`."""
        self._inside(f"page.customUserAgent = {json.dumps(agent)};")
        self.send("browsingContext.reload", context=self.page, wait="none")

    def _input_method(self, script: str) -> None:
        self._inside("""globalThis.method ??= Cc["@mozilla.org/text-input-processor;1"].createInstance(Ci.nsITextInputProcessor);
            if (!method.beginInputTransactionForTests(window)) throw new Error("no input method"); """ + script)

    def compose(self, text: str) -> None:
        """Has an input method show `text` in the field, which isn't done yet."""
        self._input_method(f"method.setPendingCompositionString({json.dumps(text)}); method.appendClauseToPendingComposition({len(text)}, method.ATTR_RAW_CLAUSE); "
                           f"method.setCaretInPendingComposition({len(text)}); method.flushPendingComposition();")

    def commit(self, text: str) -> None:
        """Ends what `compose` began, with `text`."""
        self._input_method(f"method.commitCompositionWith({json.dumps(text)});")

    def readings(self) -> list[tuple[str, str, object]]:
        """What a screen reader finds, in its order: the role, the name, and a number for the thing itself."""
        found = self._inside("""const service = Cc["@mozilla.org/accessibilityService;1"].getService(Ci.nsIAccessibilityService);
            globalThis.reader = service; globalThis.things ??= [];
            for (let left = 100; left > 0 && !service.getAccessibleFor(gBrowser.selectedBrowser)?.firstChild?.firstChild; left--) await new Promise((done) => setTimeout(done, 50));
            const found = [], left = [service.getAccessibleFor(gBrowser.selectedBrowser).firstChild];
            while (left.length > 0) {
                const each = left.pop(); let number = things.indexOf(each);
                if (number < 0) number = things.push(each) - 1;
                found.push([service.getStringRole(each.role), each.name ?? "", number]);
                const own = []; for (let child = each.firstChild; child; child = child.nextSibling) own.push(child);
                left.push(...own.reverse());
            }
            return found;""")
        return [(ROLES.get(role, role), name, number) for role, name, number in found]

    def with_chooser(self, opens: Callable[[], None], file: Path | None) -> None:
        """Does `opens`, which has the browser ask for a file, and chooses this one, or none."""
        before = len(self.events)
        opens()
        while not (asked := [each["params"] for each in self.events[before:] if each["method"] == "input.fileDialogOpened"]):
            self._take(self.ends)
        if file:
            self.send("input.setFiles", context=self.page, element={"sharedId": asked[0]["element"]["sharedId"]}, files=[str(file)])
        else:
            self.send("script.callFunction", target={"context": self.page}, awaitPromise=False, arguments=[{"sharedId": asked[0]["element"]["sharedId"]}],
                      functionDeclaration="(input) => { input.dispatchEvent(new Event('cancel')); }")

    def pages(self) -> list[str]:
        """The address of each page that the browser has open."""
        return [each["url"] for each in self.send("browsingContext.getTree")["contexts"]]

    def show(self) -> None:
        """Puts this page before the others."""
        self.send("browsingContext.activate", context=self.page)
