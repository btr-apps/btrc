"""The DOM provider's composite views from BTRC, in headless Chrome: tests/native/gui/web/Composites.btrc.

The program is built for web-wasm32 through both compilers and the
link plan (tests/harness/webgpu_browser.py). It makes a window with a
toolbar, a split layout with a navigation sidebar, a tab view, a table of
100,000 rows, a popover and a content dialog, and prints a line for each
event its handlers get.

The test reads Chrome's accessibility tree over the DevTools protocol and
acts through the browser's input, as test_ui_web_views.py does for the C
probe: it presses toolbar buttons, a toggle and a menu item, types in the
search field, chooses a sidebar item, selects, activates and checks table
rows, sorts, scrolls the table to row 50,000, selects, closes and adds tabs,
light-dismisses the popover and answers the dialog. It then checks the
program's lines: each handler heard its event once the provider delivered
it, the data source was asked only for the rows near the screen, and
closing the window closed its composite views.

Skips when emcc with a built sysroot or Chrome is missing.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path

from tests.harness.webgpu_browser import DevTools, WebProgram, WebToolchain
from tests.unit.python.test_ui_web_views import Tree, prop

REPO = Path(__file__).resolve().parents[3]
PROGRAM = REPO / "tests/native/gui/web/Composites.btrc"
STEP_TIMEOUT = 30.0
ROWS = 100000
ROW_HEIGHT = 32
FAR_ROW = 50000


class Page:
    """Drives the program's page: waits for its lines and acts as a person would."""

    def __init__(self, tools: DevTools) -> None:
        self.tools = tools

    def lines(self) -> list[str]:
        return json.loads(self.tools.evaluate("JSON.stringify(window.btrcLines || [])") or "[]")

    def wait(self, line: str) -> list[str]:
        """The program's lines once one starts with `line`."""
        deadline = time.monotonic() + STEP_TIMEOUT
        while time.monotonic() < deadline:
            printed = self.lines()
            if any(text.startswith(line) for text in printed):
                return printed
            if any(text.startswith("stderr:") or text.startswith("FAIL") for text in printed):
                raise AssertionError(f"the program failed before {line!r}: {printed}")
            time.sleep(0.05)
        raise TimeoutError(f"the program never printed {line!r}: {self.lines()}")

    def center(self, element: str) -> tuple[float, float]:
        """The center of the element a JavaScript expression names."""
        box = self.tools.evaluate(
            f"(() => {{ const e = {element}; if (!e) return null; const r = e.getBoundingClientRect();"
            " return [r.left + r.width / 2, r.top + r.height / 2]; })()"
        )
        assert box is not None, element
        return box[0], box[1]

    def click_at(self, x: float, y: float, count: int = 1) -> None:
        for clicks in range(1, count + 1):
            for kind in ("mousePressed", "mouseReleased"):
                self.tools.send(
                    "Input.dispatchMouseEvent",
                    {
                        "type": kind,
                        "x": x,
                        "y": y,
                        "button": "left",
                        "clickCount": clicks,
                    },
                )

    def click(self, selector: str, count: int = 1) -> None:
        self.click_at(*self.center(f"document.querySelector({json.dumps(selector)})"), count=count)

    def key(self, name: str, code: int) -> None:
        for kind in ("keyDown", "keyUp"):
            self.tools.send(
                "Input.dispatchKeyEvent",
                {"type": kind, "key": name, "code": name, "windowsVirtualKeyCode": code},
            )

    def click_button(self, text: str) -> None:
        """Clicks the button whose text is `text`, as the views' buttons and the sidebar's entries are."""
        element = (
            "Array.prototype.find.call(document.querySelectorAll('button'),"
            f" b => b.textContent.trim() === {json.dumps(text)})"
        )
        self.click_at(*self.center(element))


def verify_button_roles(tools: DevTools) -> None:
    """Inspect the real controls, including inline toggles outside the window toolbar."""

    def appearance(name: str) -> dict:
        return json.loads(
            tools.evaluate(
                """(name => {
                    const button = [...document.querySelectorAll("button[data-btrc-id]")]
                        .find(b => (b.getAttribute("aria-label") || b.textContent) === name);
                    const s = getComputedStyle(button);
                    const r = button.getBoundingClientRect();
                    const ctx = document.createElement("canvas").getContext("2d");
                    function luminance(color) {
                        ctx.fillStyle = color;
                        ctx.fillRect(0, 0, 1, 1);
                        const rgb = [...ctx.getImageData(0, 0, 1, 1).data].map(n => n / 255)
                            .map(n => n <= 0.04045 ? n / 12.92 : Math.pow((n + 0.055) / 1.055, 2.4));
                        return 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2];
                    }
                    const fg = luminance(s.color), bg = luminance(s.backgroundColor);
                    return JSON.stringify({
                        fill: s.backgroundColor, ink: s.color, size: [r.width, r.height],
                        contrast: (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05),
                        outline: s.outlineStyle, pressed: button.getAttribute("aria-pressed")
                    });
                })("""
                + json.dumps(name)
                + ")"
            )
        )

    def toggle(name: str, pressed: bool) -> None:
        button = f"""document.querySelector('button[aria-label="{name}"]')"""
        tools.evaluate(f"{button}.click()")
        tools.wait_for(f"""{button}.getAttribute("aria-pressed") === "{str(pressed).lower()}" """)

    for theme in ("light", "dark"):
        tools.send("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": theme}]})
        primary, remove = appearance("Details"), appearance("Remove")
        assert primary["pressed"] is None and remove["pressed"] is None
        assert primary["fill"] != remove["fill"] and min(primary["contrast"], remove["contrast"]) >= 4.5
        for name, expected in (("Cycle", primary), ("Record", remove)):
            idle = appearance(name)
            assert idle["pressed"] == "false"
            toggle(name, True)
            active = appearance(name)
            assert idle["size"] == active["size"] and idle["fill"] != active["fill"]
            assert active["fill"] == expected["fill"] and active["contrast"] >= 4.5
            if name == "Record":
                assert idle["ink"] != active["ink"] and idle["contrast"] >= 4.5
            toggle(name, False)
            assert appearance(name) == idle

    tools.send("Emulation.setEmulatedMedia", {"features": [{"name": "forced-colors", "value": "active"}]})
    toggle("Record", True)
    assert appearance("Record")["outline"] != "none"
    toggle("Record", False)
    tools.send("Emulation.setEmulatedMedia", {"features": []})


def drive(tools: DevTools, url: str) -> None:
    page = Page(tools)
    tools.attach()
    tools.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": 1100, "height": 800, "deviceScaleFactor": 1, "mobile": False},
    )
    tools.send("Emulation.setFocusEmulationEnabled", {"enabled": True})
    tools.send("Accessibility.enable")
    tools.navigate(url)
    page.wait("ready")
    tools.wait_for(
        "document.querySelector('.btrc-grid tbody tr[aria-rowindex=\"2\"] .btrc-cell-text')?.textContent === 'Row 0'"
    )

    tree = Tree(tools)
    roles = tree.roles()
    assert {
        "toolbar",
        "navigation",
        "grid",
        "row",
        "gridcell",
        "tablist",
        "tab",
        "tabpanel",
    } <= roles, roles
    assert len(tree.named("button", "Add")) == 1
    sidebar = tree.named("button", "Sidebar")
    assert len(sidebar) == 1 and prop(sidebar[0], "pressed") == "false"
    assert len(tree.named("searchbox", "Search")) == 1 or len(tree.named("searchbox", "Search rows")) == 1
    more = tree.named("button", "More")
    assert len(more) == 1 and prop(more[0], "hasPopup") == "menu"
    assert len(tree.named("navigation", "Sidebar")) == 1
    assert len(tree.named("grid", "Rows")) == 1
    assert len(tree.named("tablist", "Documents")) == 1
    notes = tree.named("tab", "Notes")
    assert len(notes) == 1 and prop(notes[0], "selected") is True
    assert len(tree.named("button", "Close Photos")) == 1
    assert len(tree.named("button", "New tab")) == 1
    assert len(tree.named("button", "Details")) == 1 and len(tree.named("button", "Remove")) == 1
    verify_button_roles(tools)
    grid = json.loads(
        tools.evaluate(
            "JSON.stringify({rows: document.querySelector('[role=grid]').getAttribute('aria-rowcount'),"
            " pool: document.querySelectorAll('.btrc-grid tbody tr').length,"
            f" visible: Math.ceil(document.querySelector('.btrc-grid').clientHeight / {ROW_HEIGHT}) + 1}})"
        )
    )
    assert grid["rows"] == str(ROWS + 1), grid
    assert grid["pool"] <= grid["visible"] + 8, grid

    # The toolbar: a button, a toggle, the search field and a menu.
    page.click(".btrc-toolbar [data-btrc-item='1']")
    page.wait("toolbar pressed add")
    page.click(".btrc-toolbar [data-btrc-item='2']")
    page.wait("toolbar toggled sidebar true")
    tools.wait_for("document.activeElement === document.querySelector(\".btrc-toolbar [data-btrc-item='3']\")")
    tools.send("Input.insertText", {"text": "abc"})
    page.wait("toolbar searched find abc")
    page.click(".btrc-toolbar [data-btrc-item='4']")
    tools.wait_for("document.querySelector('.btrc-context-menu [role=menuitem]') !== null")
    page.click(".btrc-context-menu [role=menuitem]")
    page.wait("menu chose 90")

    # The sidebar.
    page.click_button("Recent")
    page.wait("split selected recent now recent")

    # The table: select, activate, check, sort.
    page.click(".btrc-grid tbody tr[aria-rowindex='4'] td[data-col='0']")
    page.wait("table selection 2")
    tools.wait_for(
        """(() => {
            const grid = document.querySelector('[role=grid]');
            const row = document.getElementById(grid.getAttribute('aria-activedescendant'));
            return row && grid.contains(row) && row.getAttribute('aria-selected') === 'true'
                && row.getAttribute('aria-rowindex') === '4';
        })()"""
    )
    page.click(".btrc-grid tbody tr[aria-rowindex='3'] input[type=checkbox]")
    page.wait("table toggled 1 done true")
    tools.evaluate("window.firstCell = document.querySelector('.btrc-grid tbody td'); void 0")
    page.click(".btrc-grid th button")
    page.wait("table sort name true")
    tools.wait_for("document.querySelector('[role=columnheader]').getAttribute('aria-sort') === 'ascending'")
    # The accessible header keeps focus. Return sorts again, without activating the selected row.
    assert tools.evaluate("document.activeElement === document.querySelector('.btrc-grid th button')")
    page.key("Enter", 13)
    page.wait("table sort name false")
    tools.wait_for("document.querySelector('[role=columnheader]').getAttribute('aria-sort') === 'descending'")
    assert tools.evaluate("window.firstCell === document.querySelector('.btrc-grid tbody td')")
    assert tools.evaluate("document.activeElement === document.querySelector('.btrc-grid th button')")

    # The editor belongs to row 2 even when its DOM row is recycled on a far jump.
    page.click(".btrc-grid tbody tr[aria-rowindex='4'] td[data-col='0']", count=2)
    page.wait("table activated 2")
    tools.wait_for("""document.activeElement.matches('.btrc-grid tbody input[type="text"]')""")
    tools.send("Input.insertText", {"text": "Renamed"})
    tools.evaluate(f"document.querySelector('.btrc-grid').scrollTop = {FAR_ROW * ROW_HEIGHT}")
    page.wait("table edited 2 name Renamed")
    tools.wait_for("!document.querySelector('[role=grid]').hasAttribute('aria-activedescendant')")
    assert tools.evaluate("""!document.querySelector('.btrc-grid tbody input[type="text"]')""")
    tools.wait_for(
        "(() => { const g = document.querySelector('.btrc-grid'); const first = Math.floor(g.scrollTop / 32);"
        " const tr = document.querySelector('.btrc-grid tbody tr[aria-rowindex=\"' + (first + 2) + '\"]');"
        " const text = tr && tr.querySelector('.btrc-cell-text').textContent;"
        f" return first >= {FAR_ROW - 20} && text === 'Row ' + first; }})()",
        timeout=STEP_TIMEOUT,
    )

    # The tabs: select one, close another, add one.
    page.click("[role=tab][data-tab='2']")
    page.wait("tabs selected photos")
    tools.wait_for("document.querySelector(\"[role=tab][data-tab='2']\").getAttribute('aria-selected') === 'true'")
    # Drag Photos before Notes. The strip, selected page and program must agree.
    tools.evaluate(
        """(() => {
            const list = document.querySelector('[role=tablist]');
            const photos = list.querySelector('[data-tab="2"]');
            const dataTransfer = new DataTransfer();
            photos.dispatchEvent(new DragEvent('dragstart', {bubbles: true, dataTransfer}));
            list.dispatchEvent(new DragEvent('drop', {clientX: list.getBoundingClientRect().left, dataTransfer}));
        })()"""
    )
    page.wait("tabs moved photos to 0, now photos,notes")
    assert tools.evaluate(
        """document.querySelector('[role=tablist] > [role=tab]').getAttribute('aria-selected') === 'true'"""
    )
    page.click("[role=tab][data-tab='1'] .btrc-tab-close")
    page.wait("tabs closed notes")
    tools.wait_for("!document.querySelector(\"[role=tab][data-tab='1']\")")
    page.click(".btrc-tab-add")
    page.wait("tabs added drafts")
    tree = Tree(tools)
    drafts = tree.named("tab", "Drafts")
    assert len(drafts) == 1 and prop(drafts[0], "selected") is True
    assert len(tree.named("tab", "Notes")) == 0

    # The popover, shown below its button and dismissed by a click outside the window.
    page.click_button("Details")
    page.wait("popover shown true")
    tools.wait_for("document.querySelector('.btrc-popover').matches(':popover-open')")
    assert tools.evaluate("document.querySelector('.btrc-popover').textContent.includes('Row details')")
    page.click_at(1080, 780)
    page.wait("popover dismissed by person true")
    tools.wait_for("!document.querySelector('.btrc-popover').matches(':popover-open')")

    # The dialog, answered with its default button.
    page.click_button("Remove")
    page.wait("dialog shown true")
    tools.wait_for("document.querySelector('dialog.btrc-dialog').open")
    tree = Tree(tools)
    assert len(tree.named("dialog", "Delete the row?")) == 1
    assert tools.evaluate("document.activeElement.textContent") == "Delete"
    page.click("dialog.btrc-dialog footer button.btrc-default")
    page.wait("dialog dismissed primary")
    tools.wait_for("!document.querySelector('dialog.btrc-dialog').open")

    page.click(".btrc-toolbar [data-btrc-item='5']")
    page.wait("closed")


def test_web_composite_views_from_btrc_take_a_persons_input(tmp_path: Path, compiler, request, monkeypatch) -> None:
    monkeypatch.setenv("BTRC_HOME", str(REPO / "src"))
    toolchain = WebToolchain.require()
    program = WebProgram(toolchain, tmp_path / "composites", timeout=240.0)
    generated, plan = program.compile(PROGRAM.read_text(encoding="utf-8"), "composites")
    if compiler == "btrc":
        reference = generated
        generated = program.directory / "selfhost.c"
        plan = program.directory / "selfhost.plan.json"
        command = [
            str(request.getfixturevalue("immutable_btrcc")),
            "--no-cache",
            "--target",
            "web-wasm32",
            "--emit-link-plan",
            str(plan),
            "-o",
            str(generated),
            str(reference.with_suffix(".btrc")),
        ]
        compiled = subprocess.run(
            command,
            cwd=REPO,
            env=program.environment(),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        assert compiled.returncode == 0, compiled.stdout + compiled.stderr
        assert generated.read_bytes() == reference.read_bytes(), "btrcc and btrcpy emitted different C"
    program.link(generated, plan, "composites")

    report = program.run(devtools=drive)
    output = list(report.output)
    failures = [line for line in output if line.startswith("FAIL") or line.startswith("stderr:")]
    assert report.error is None and report.status == 0 and not failures, (
        report.error,
        output,
    )

    assert report.line("available") == "toolbar true split true tabs true table true popover true dialog true"
    # Each event reached its handler once, with the item's string id.
    for line in (
        "toolbar pressed add",
        "toolbar toggled sidebar true",
        "toolbar searched find abc",
        "menu chose 90",
        "split selected recent now recent",
        "table selection 2",
        "table activated 2",
        "table edited 2 name Renamed",
        "table toggled 1 done true",
        "table sort name true",
        "table sort name false",
        "tabs selected photos",
        "tabs moved photos to 0, now photos,notes",
        "tabs closed notes, now photos with photos selected",
        "tabs added drafts, now photos,drafts",
        "popover shown true",
        "popover dismissed by person true, shown false",
        "dialog shown true",
        "dialog dismissed primary, shown false",
        "toolbar pressed finish",
    ):
        assert output.count(line) == 1, (line, output)
    assert [line for line in output if line.startswith("table selection ")] == ["table selection 2"]
    # Setters raise nothing: selecting a sidebar item, a sort, a tab and sizing panes from the program printed no event.
    assert not any(
        line.startswith("split selected library") or line.startswith("tabs selected drafts") for line in output
    )

    # The data source was asked for the rows near the top and near row 50,000, never the rows between.
    asked = re.fullmatch(r"(\d+) rows of (\d+): (.*)", report.line("table asked"))
    assert asked is not None, report.line("table asked")
    distinct, total, runs = (
        int(asked.group(1)),
        int(asked.group(2)),
        asked.group(3).split(),
    )
    assert total == ROWS
    assert 0 < distinct <= 400, report.line("table asked")
    for run in runs:
        first, last = (int(part) for part in run.split("-"))
        near_top = last < 200
        near_far = first >= FAR_ROW - 200 and last <= FAR_ROW + 200
        assert near_top or near_far, (run, runs)
    assert any(int(run.split("-")[1]) < 200 for run in runs) and any(
        int(run.split("-")[0]) >= FAR_ROW - 200 for run in runs
    ), runs

    # Closing the window closed the toolbar, the split layout, the dialog and the views in its panes, and hid the popover.
    assert report.line("closed") == "toolbar true split true dialog true table true tabs true popover shown false"
    print(f"REPORT web composites from BTRC: {report.line('table asked')}")
