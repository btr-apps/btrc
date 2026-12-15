"""The composite views of the web toolkit, as Chrome shows them and as a person uses them.

The state of every view is C (src/stdlib/UI/Native/Web/WebDomViews.c); the
first test runs it built for the host, with ASan and UBSan, reporting in the
page's place (tests/native/gui/web/views_host.c). The second builds the probe
tests/native/gui/web/views_probe.c with emcc and opens it in headless Chrome:
it reads Chrome's own accessibility tree over the DevTools protocol and acts
through the browser's input (`Input.dispatchMouseEvent` and
`Input.dispatchKeyEvent`): toolbar buttons, a toggle, rows, a check box, the
keyboard, a scroll of 100,000 rows, tabs, a popover's light dismissal and a
dialog's button.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.harness.native import ProviderSources
from tests.harness.webgpu_browser import WebToolchain, run_script

REPO = Path(__file__).resolve().parents[3]
NATIVE = REPO / "src/stdlib/UI/Native"
WEB = NATIVE / "Web"
SOURCES = ProviderSources.of("web-wasm32", "UI/Native/Web/WebApplication.btrc").sources
STRICT = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-pedantic-errors"]
# EM_JS bodies are string literals longer than C99's 4095 characters, so emcc
# builds without -pedantic-errors, as the other web tests do.
WEB_STRICT = ["-std=c11", "-Wall", "-Wextra", "-Werror"]


def test_web_views_keep_their_state_and_report_without_a_browser(tmp_path):
    cc = (
        "/usr/bin/clang"
        if sys.platform == "darwin" and Path("/usr/bin/clang").is_file()
        else (shutil.which("cc") or shutil.which("clang") or shutil.which("gcc"))
    )
    if cc is None:
        pytest.skip("needs a C compiler")
    sanitizers = [] if sys.platform == "win32" else ["-fsanitize=address,undefined", "-fno-omit-frame-pointer", "-g"]
    program = tmp_path / "views_host"
    compile_env = (
        {
            key: value
            for key, value in os.environ.items()
            if key not in {"DEVELOPER_DIR", "SDKROOT", "NIX_CFLAGS_COMPILE", "NIX_LDFLAGS", "MACOSX_DEPLOYMENT_TARGET"}
        }
        if sys.platform == "darwin"
        else None
    )
    built = subprocess.run(
        [
            cc,
            *STRICT,
            *sanitizers,
            f"-I{WEB}",
            f"-I{NATIVE}",
            REPO / "tests/native/gui/web/views_host.c",
            *SOURCES,
            "-lm",
            "-o",
            program,
        ],
        capture_output=True,
        text=True,
        timeout=300,
        env=compile_env,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    environment = {**os.environ, "ASAN_OPTIONS": "detect_leaks=0" if sys.platform == "darwin" else "detect_leaks=1"}
    result = subprocess.run([program], capture_output=True, text=True, timeout=60, env=environment, check=False)
    assert result.returncode == 0 and "PASS web composite views" in result.stdout, result.stdout + result.stderr


def build(directory):
    toolchain = WebToolchain.require()
    command = [
        toolchain.emcc,
        *WEB_STRICT,
        f"-I{WEB}",
        f"-I{NATIVE}",
        str(REPO / "tests/native/gui/web/views_probe.c"),
        *map(str, SOURCES),
        "-sEXPORTED_RUNTIME_METHODS=UTF8ToString,stringToNewUTF8",
        "-o",
        str(directory / "probe.js"),
    ]
    built = subprocess.run(command, capture_output=True, text=True, timeout=600, check=False)
    assert built.returncode == 0, built.stderr
    return toolchain


class Tree:
    """Chrome's accessibility tree of the page."""

    def __init__(self, devtools):
        self.nodes = [node for node in devtools.send("Accessibility.getFullAXTree")["nodes"] if not node.get("ignored")]

    def named(self, role, name):
        return [
            node
            for node in self.nodes
            if node.get("role", {}).get("value") == role and node.get("name", {}).get("value") == name
        ]

    def roles(self):
        return {node.get("role", {}).get("value") for node in self.nodes}


def prop(node, name):
    for item in node.get("properties", []):
        if item["name"] == name:
            return item["value"].get("value")
    return None


def test_web_views_are_semantic_html_a_person_can_use(tmp_path):
    toolchain = build(tmp_path)
    seen = {}

    def drive(devtools, url):
        devtools.open(url)
        devtools.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
        devtools.send("Accessibility.enable")
        devtools.wait_for("window.btrcReady === true")
        devtools.wait_for(
            "document.querySelector('.btrc-grid tbody tr[aria-rowindex=\"2\"] .btrc-cell-text')?.textContent === 'Row 0'"
        )

        tree = Tree(devtools)
        assert len(tree.named("toolbar", "Views")) == 1, tree.roles()
        assert len(tree.named("button", "Add")) == 1
        sidebar = tree.named("button", "Sidebar")
        assert len(sidebar) == 1 and prop(sidebar[0], "pressed") == "false"
        assert len(tree.named("searchbox", "Search")) == 1
        assert len(tree.named("button", "More")) == 1 and prop(tree.named("button", "More")[0], "hasPopup") == "menu"
        assert len(tree.named("navigation", "Sidebar")) == 1
        assert {"grid", "columnheader", "row", "gridcell", "tablist", "tab", "tabpanel"} <= tree.roles(), tree.roles()
        tabs = [node.get("name", {}).get("value") for node in tree.nodes if node.get("role", {}).get("value") == "tab"]
        assert len(tree.named("tab", "Notes")) == 1 and prop(tree.named("tab", "Notes")[0], "selected") is True, tabs
        assert len(tree.named("button", "New tab")) == 1
        assert len(tree.named("button", "Close Photos")) == 1
        grid = json.loads(
            devtools.evaluate(
                "JSON.stringify({rows: document.querySelector('[role=grid]').getAttribute('aria-rowcount'),"
                " pool: document.querySelectorAll('.btrc-grid tbody tr').length,"
                " visible: Math.ceil(document.querySelector('.btrc-grid').clientHeight / 32) + 1})"
            )
        )
        assert grid["rows"] == "100001"
        assert grid["pool"] <= grid["visible"] + 8, grid

        def center(selector):
            box = devtools.evaluate(
                f"(() => {{ const r = document.querySelector({json.dumps(selector)}).getBoundingClientRect();"
                " return [r.left + r.width / 2, r.top + r.height / 2]; })()"
            )
            assert box is not None, selector
            return box

        def click(selector, count=1, modifiers=0):
            x, y = center(selector)
            for clicks in range(1, count + 1):
                for kind in ("mousePressed", "mouseReleased"):
                    devtools.send(
                        "Input.dispatchMouseEvent",
                        {"type": kind, "x": x, "y": y, "button": "left", "clickCount": clicks, "modifiers": modifiers},
                    )

        def key(name, code):
            for kind in ("keyDown", "keyUp"):
                devtools.send(
                    "Input.dispatchKeyEvent", {"type": kind, "key": name, "code": name, "windowsVirtualKeyCode": code}
                )

        click(".btrc-toolbar [data-btrc-item='1']")
        click(".btrc-toolbar [data-btrc-item='2']")
        devtools.wait_for(
            "document.querySelector(\".btrc-toolbar [data-btrc-item='2']\").getAttribute('aria-pressed') === 'true'"
        )
        click(".btrc-grid tbody tr[aria-rowindex='5'] td[data-col='0']")
        click(".btrc-grid tbody tr[aria-rowindex='4'] td[data-col='0']", count=2)
        click(".btrc-grid tbody tr[aria-rowindex='3'] input[type=checkbox]")
        click(".btrc-grid th button")
        devtools.wait_for("document.querySelector('[role=columnheader]').getAttribute('aria-sort') === 'ascending'")
        devtools.send("Runtime.evaluate", {"expression": "document.querySelector('.btrc-grid').focus()"})
        key("ArrowDown", 40)
        devtools.wait_for(
            "document.querySelector('.btrc-grid tbody tr[aria-rowindex=\"5\"]').getAttribute('aria-selected') === 'true'"
        )

        # Observe the first layout at each new height, before the next frame can mask a stale pool.
        def resize_grid(contract):
            expression = """
                new Promise(done => {
                    const g = document.querySelector('.btrc-grid');
                    const table = g.querySelector('table');
                    const observer = new ResizeObserver(() => {
                        observer.disconnect();
                        const height = g.clientHeight - table.tHead.offsetHeight;
                        const rows = table.tBodies[0].rows;
                        const active = document.getElementById(table.getAttribute('aria-activedescendant'));
                        done({pool: rows.length, visible: Math.ceil(height / rows[0].offsetHeight) + 1,
                              focused: document.activeElement === table,
                              selected: active?.getAttribute('aria-selected') === 'true'});
                    });
                    observer.observe(g);
                    g.style.maxHeight = CONTRACT ? Math.floor(g.clientHeight / 2) + 'px' : '';
                })
            """.replace("CONTRACT", json.dumps(contract))
            state = devtools.send(
                "Runtime.evaluate", {"awaitPromise": True, "returnByValue": True, "expression": expression}
            )["result"]["value"]
            assert state["visible"] <= state["pool"] <= state["visible"] + 8, state
            assert state["focused"] and state["selected"], state
            return state["pool"]

        compact = resize_grid(True)
        assert compact < resize_grid(False) == grid["pool"]

        # A scroll far down: the pool rebinds by index, and the rows on screen fill from BTRC's answer.
        frames = devtools.send(
            "Runtime.evaluate",
            {
                "awaitPromise": True,
                "returnByValue": True,
                "expression": "new Promise(done => { const g = document.querySelector('.btrc-grid'); const times = []; let last = 0;"
                " function step(t) { if (last) times.push(t - last); last = t;"
                "   if (times.length < 90) { g.scrollTop += 900; requestAnimationFrame(step); } else done(JSON.stringify(times)); }"
                " requestAnimationFrame(step); })",
            },
        )["result"]["value"]
        top = devtools.wait_for(
            "(() => { const g = document.querySelector('.btrc-grid'); const first = Math.floor(g.scrollTop / 32);"
            " const tr = document.querySelector('.btrc-grid tbody tr[aria-rowindex=\"' + (first + 2) + '\"]');"
            " const text = tr && tr.querySelector('.btrc-cell-text').textContent;"
            " return text === 'Row ' + first ? first : 0; })()",
            timeout=20,
        )
        assert top > 1000, top
        pool = devtools.evaluate("document.querySelectorAll('.btrc-grid tbody tr').length")
        assert pool <= grid["visible"] + 8, pool
        assert devtools.evaluate("!document.querySelector('[role=grid]').hasAttribute('aria-activedescendant')")
        seen["frames"] = frames

        click("[role=tab][data-tab='2']")
        devtools.wait_for(
            "document.querySelector(\"[role=tab][data-tab='2']\").getAttribute('aria-selected') === 'true'"
        )
        click("[role=tab][data-tab='1'] .btrc-tab-close")
        devtools.wait_for("!document.querySelector(\"[role=tab][data-tab='1']\")")
        click(".btrc-tab-add")

        devtools.evaluate("window.btrcShowPopover = true")
        devtools.wait_for("document.querySelector('.btrc-popover').matches(':popover-open')")
        for kind in ("mousePressed", "mouseReleased"):
            devtools.send(
                "Input.dispatchMouseEvent", {"type": kind, "x": 5, "y": 400, "button": "left", "clickCount": 1}
            )
        devtools.wait_for("!document.querySelector('.btrc-popover').matches(':popover-open')")

        devtools.evaluate("window.btrcShowDialog = true")
        devtools.wait_for("document.querySelector('dialog.btrc-dialog').open")
        tree = Tree(devtools)
        assert len(tree.named("dialog", "Save changes?")) == 1
        assert devtools.evaluate("document.activeElement.textContent") == "Save"
        click("dialog.btrc-dialog footer button.btrc-default")
        devtools.wait_for("!document.querySelector('dialog.btrc-dialog').open")
        devtools.evaluate("window.btrcDone = true")

    report = run_script(toolchain, tmp_path, "probe.js", timeout=180, devtools=drive)
    assert report.error is None, (report.error, report.output)
    assert report.status == 0, report.output
    events = [line for line in report.output if line.startswith("EVENT ")]

    def heard(prefix):
        return any(line.startswith(prefix) for line in events)

    assert heard("EVENT 54 1 0"), events  # TOOLBAR_ITEM Add
    assert heard("EVENT 55 2 1"), events  # TOOLBAR_TOGGLE Sidebar on
    assert heard("EVENT 61 "), events  # TABLE_SELECTION
    assert heard("EVENT 62 2 "), events  # TABLE_ACTIVATED row 2
    assert heard("EVENT 66 1 1 1"), events  # TABLE_TOGGLED row 1, column 1, checked
    assert heard("EVENT 63 0 1"), events  # TABLE_SORT ascending
    assert heard("EVENT 69 2 "), events  # TAB_SELECTED
    assert heard("EVENT 70 1 "), events  # TAB_CLOSE_REQUESTED
    assert heard("EVENT 72 "), events  # TAB_ADD_REQUESTED
    assert heard("EVENT 67 1 "), events  # POPOVER_CLOSED by the person
    assert heard("EVENT 68 1 "), events  # DIALOG_CLOSED with Save
    assert heard("EVENT visible "), events
    times = json.loads(seen["frames"])
    long_frames = sum(1 for interval in times if interval > 1000.0 / 60.0 * 1.5)
    print(f"REPORT web scroll frames={len(times)} long={long_frames} worstMs={max(times):.1f}")
