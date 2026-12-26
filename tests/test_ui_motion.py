#!/usr/bin/env python3
"""What `View.animate` does: a view goes to its new place, size, opacity and color on a spring, fades when it comes or goes, and is there
at once for a person who wants no motion. The numbers are what a person sees in each frame, as the backend gets it."""

from __future__ import annotations

import unittest

import test_ui_contract
import test_stdlib_ui

# A backend that keeps where it has to show each view, and how often it was told.
BACKEND = test_ui_contract.RENEWED[:test_ui_contract.RENEWED.index("void main()")].replace(
    "import Library.Core.Data.JSON;", "import Library.Core.Data.JSON;\nimport Library.Testing.Measure;\nimport Library.UI.Motion.Spring;").replace(
    "public Told() {}", """public Map<Handle<View>, Point> shifts = {};
	public Map<Handle<View>, Size> sizes = {};
	public i64 shiftCount = 0;
	public i64 asked = 0;
	public bool isCalm = false;
	public Told() {}""").replace(
    "public void shiftNode(Handle<View> _handle, f64 _x, f64 _y) {}", """public void shiftNode(Handle<View> handle, f64 x, f64 y) {
		self.shifts[handle] = Point(x, y);
		self.shiftCount += 1;
	}""").replace(
    "public void arrangeNode(Handle<View> _handle, f64 _x, f64 _y, f64 _width, f64 _height) {}",
    "public void arrangeNode(Handle<View> handle, f64 _x, f64 _y, f64 width, f64 height) { self.sizes[handle] = Size(width, height); }").replace(
    "public bool reducesMotion { get => false; }", "public bool reducesMotion { get => self.isCalm; }").replace(
    "@noThrow public void askForFrame() {}", "@noThrow public void askForFrame() { self.asked += 1; }") + """
const f64 FRAME = 1.0 / 120.0;

/// Goes on until nothing moves, and returns in how many frames.
i64 rest(UISession session, Told backend) {
	i64 frames = 0;
	i64 before = -1;
	while (backend.asked != before && frames < 1000) {
		before = backend.asked;
		session.frame(FRAME, () => {});
		frames += 1;
	}
	return frames;
}
"""

PLACES = BACKEND + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 120.0);
	try {
		State<bool> isOpen = State(true);
		State<bool> isThere = State(false);
		State<f64> width = State(100.0);
		View top = UI.label("top").height(100.0).visible(isOpen.value);
		View inner = UI.label("inner").height(20.0);
		View below = UI.column([inner], gap = 0.0);
		View side = UI.column([], gap = 0.0).align(LayoutAlign.Start);
		View late = UI.label("late").visible(isThere.value);
		UI.window("Motion", 200, 400).body(UI.column([top, below, side, late], gap = 0.0).animate()).mount(session.host);
		session.host.bind(side.handle, (live) => { live.tree.setPreferredSize(side.handle, width.value, 10.0); });
		ViewTree tree = session.tree;
		session.sync();
		Console.print(f"at first: {backend.shiftCount} shifts, asked {rest(session, backend)}");

		// The view above goes. What is below has its new place at once, and is seen where it was.
		isOpen.value = false;
		session.sync();
		Rect? place = session.host.layout.frame.rectOf(tree, below.handle);
		Console.print(f"going: {tree.isVisible(top.handle)} {tree.isLeaving(top.handle)}, place {place.y || -1.0}, seen {backend.shifts[below.handle].y || 0.0} below, the one in it {backend.shifts.has(inner.handle)}");
		// It never turns around, and a frame tells of each view that moves by itself once.
		f64 last = 100.0;
		bool isSteady = true;
		backend.shiftCount = 0;
		for (i64 i = 0; i < 10; i += 1) {
			session.frame(FRAME, () => {});
			f64 now = backend.shifts[below.handle].y || 0.0;
			isSteady = isSteady && now < last && now > 0.0;
			last = now;
		}
		Console.print(f"on the way: steady {isSteady}, {backend.shiftCount} shifts, fading {tree.opacityOf(top.handle) > 0.0 && tree.opacityOf(top.handle) < 1.0}");

		// It comes back before it has gone. Everything goes on from where it is, with the speed that it has.
		f64 opacity = tree.opacityOf(top.handle);
		isOpen.value = true;
		session.sync();
		f64 seen = 100.0 + (backend.shifts[below.handle].y || 0.0);
		Console.print(f"back: {Math.abs(seen - last) < 0.001}, opacity stays {opacity == tree.opacityOf(top.handle)}, leaving {tree.isLeaving(top.handle)}");
		session.frame(FRAME, () => {});
		Console.print(f"goes on: {100.0 + (backend.shifts[below.handle].y || 0.0) < last}");
		i64 frames = rest(session, backend);
		Console.print(f"at rest: {backend.shifts[below.handle].y || -1.0}, opacity {tree.opacityOf(top.handle)}, in less than a second {frames < 120}");

		// To the end, and no frame after that.
		isOpen.value = false;
		session.sync();
		rest(session, backend);
		Console.print(f"gone: {tree.isVisible(top.handle)} {tree.isLeaving(top.handle)}, opacity {tree.opacityOf(top.handle)}, {backend.shifts[below.handle].y || -1.0}");

		// A size.
		width.value = 180.0;
		session.sync();
		f64 first = backend.sizes[side.handle].width || 0.0;
		session.frame(FRAME, () => {});
		f64 second = backend.sizes[side.handle].width || 0.0;
		rest(session, backend);
		Console.print(f"width: {first}, then more {second > 100.0 && second < 180.0}, at last {backend.sizes[side.handle].width || 0.0}");

		// A view that was hidden from the start fades like any other when it comes.
		isThere.value = true;
		session.sync();
		f64 begin = tree.opacityOf(late.handle);
		session.frame(FRAME, () => {});
		f64 next = tree.opacityOf(late.handle);
		rest(session, backend);
		Console.print(f"the first time: {begin}, then more {next > 0.0 && next < 1.0}, at last {tree.opacityOf(late.handle)}");

		// A frame needs no memory.
		isOpen.value = true;
		session.sync();
		session.frame(FRAME, () => {});
		i64 before = Measure.allocations();
		for (i64 i = 0; i < 20; i += 1) { session.frame(FRAME, () => {}); }
		i64 made = Measure.allocations() - before;
		Console.print(f"allocations: {made}");
		rest(session, backend);

		// The window gets another size, and a person who wants less motion.
		backend.shifts.clear();
		width.value = 100.0;
		session.followWindow(Size(300.0, 300.0), null, null);
		session.sync();
		Console.print(f"a resize: {backend.shifts.length} shifts, {backend.sizes[side.handle].width || 0.0} wide");
		isOpen.value = false;
		session.sync();
		session.frame(FRAME, () => {});
		backend.isCalm = true;
		session.readColorsAgain();
		session.sync();
		Console.print(f"less motion on the way: {tree.isVisible(top.handle)}, {backend.shifts[below.handle].y || -1.0}");
		backend.shifts.clear();
		isOpen.value = true;
		session.sync();
		Console.print(f"less motion: {backend.shifts.length} shifts, opacity {tree.opacityOf(top.handle)}");
	} finally { session.close(); }
}
"""

LOOKS = BACKEND + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 400.0, 120.0);
	try {
		State<bool> isOn = State(false);
		State<f64> amount = State(1.0);
		StateList<string> songs = StateList<string>(["one", "two", "three"]);
		View box = UI.column([UI.label("in it")]).background(isOn.value ? Ink.Accent : Ink.Surface).opacity(amount.value).animate(Spring.Gentle);
		View still = UI.column([UI.label("at once")]).background(isOn.value ? Ink.Accent : Ink.Surface);
		UI.window("Looks", 200, 400).body(UI.column([box, still])).mount(session.host);
		ViewTree tree = session.tree;
		session.sync();
		Console.print(f"at first: {tree.opacityOf(box.handle)} {tree.backgroundInkOf(box.handle) == Ink.Surface}");
		isOn.value = true;
		amount.value = 0.5;
		session.sync();
		Color from = themeColor(ThemeMode.Dark, Ink.Surface);
		Color to = themeColor(ThemeMode.Dark, Ink.Accent);
		Console.print(f"one frame: {tree.backgroundOf(box.handle) == from} {tree.backgroundInkOf(box.handle) == null} {tree.opacityOf(box.handle)}, without a spring {tree.backgroundOf(still.handle) == to}");
		for (i64 i = 0; i < 12; i += 1) { session.frame(FRAME, () => {}); }
		Color? middle = tree.backgroundOf(box.handle);
		Console.print(f"on the way: {middle != from && middle != to} {tree.opacityOf(box.handle) < 1.0 && tree.opacityOf(box.handle) > 0.5}");
		rest(session, backend);
		Console.print(f"at rest: {tree.backgroundOf(box.handle) == to} {tree.backgroundInkOf(box.handle) == Ink.Accent} {tree.opacityOf(box.handle)}");
		// Another theme is there at once.
		session.dispatchEvent(UISyntheticEvent.SetTheme(ThemeMode.Light));
		session.sync();
		Console.print(f"another theme: {tree.backgroundInkOf(box.handle) == Ink.Accent}");
	} finally { session.close(); }
	// A spring is exact for any time, and one without bounce never goes past the end.
	f64 away = 100.0;
	f64 speed = 0.0;
	bool isInside = true;
	for (i64 i = 0; i < 300; i += 1) {
		SpringStep step = Spring.Quick.step(i % 3 == 0 ? 1.0 / 360.0 : 1.0 / 90.0);
		f64 next = step.away(away, speed);
		speed = step.speed(away, speed);
		away = next;
		isInside = isInside && away >= 0.0;
		if (i == 2) {
			SpringStep whole = Spring.Quick.step(1.0 / 360.0 + 2.0 / 90.0);
			Console.print(f"in one step {Math.abs(whole.away(100.0, 0.0) - away) < 1e-9} {Math.abs(whole.speed(100.0, 0.0) - speed) < 1e-6}");
		}
	}
	SpringStep far = Spring.Bouncy.step(0.25);
	Console.print(f"inside {isInside}, at rest {away < 1e-6}, a bounce goes past {far.away(100.0, 0.0) < 0.0}");
}
"""

# A list whose cells get other items, and the focus on something that isn't in view.
LISTS = BACKEND + """
void main() {
	Told backend = Told();
	UISession session = UISession.withBackend(backend, 200.0, 200.0, 120.0);
	try {
		Commands commands = session.commands;
		Command press = commands.action("press", "Press", () => {});
		Vector<View> buttons = [];
		for (i64 i = 0; i < 30; i += 1) { buttons.push(UI.button(press).height(30.0)); }
		View scroll = UI.scroll(UI.column(buttons, gap = 0.0).animate());
		UI.window("Focus", 200, 200).body(scroll).mount(session.host);
		session.sync();
		session.host.setFocus(buttons[20].handle);
		session.sync();
		Console.print(f"one frame: {session.tree.viewportScrollYOf(scroll.handle)}");
		for (i64 i = 0; i < 6; i += 1) { session.frame(FRAME, () => {}); }
		f64 middle = session.tree.viewportScrollYOf(scroll.handle);
		// Another Tab goes on from there.
		session.host.focusNext();
		session.frame(FRAME, () => {});
		f64 next = session.tree.viewportScrollYOf(scroll.handle);
		rest(session, backend);
		f64 end = session.tree.viewportScrollYOf(scroll.handle);
		Console.print(f"on the way {middle > 0.0 && middle < end}, goes on {next > middle && next < end}, at rest {end}");
		// Who scrolls meanwhile keeps the place.
		session.host.setFocus(buttons[0].handle);
		for (i64 i = 0; i < 6; i += 1) { session.frame(FRAME, () => {}); }
		f64 from = session.tree.viewportScrollYOf(scroll.handle);
		session.dispatchEvent(UISyntheticEvent.Scroll(scroll.handle, 0.0, 10.0));
		rest(session, backend);
		// What a person scrolls is under the finger, also when it has a spring.
		Console.print(f"a scroll wins {session.tree.viewportScrollYOf(scroll.handle) == from + 10.0}, {backend.shiftCount} shifts");
		backend.isCalm = true;
		session.readColorsAgain();
		session.host.setFocus(buttons[29].handle);
		session.sync();
		Console.print(f"less motion: {session.tree.viewportScrollYOf(scroll.handle)}");
	} finally { session.close(); }
}
"""


class Motion(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")

    def test_a_view_goes_to_its_place_and_fades_when_it_comes_or_goes(self):
        self.assertEqual(self._run_ui_prog(PLACES), [
            "at first: 0 shifts, asked 1",
            "going: true true, place 0, seen 100 below, the one in it false",
            # Two views are below the one that goes.
            "on the way: steady true, 20 shifts, fading true",
            "back: true, opacity stays true, leaving false",
            "goes on: true",
            "at rest: 0, opacity 1, in less than a second true",
            "gone: false false, opacity 1, 0",
            "width: 100, then more true, at last 180",
            "the first time: 0, then more true, at last 1",
            "allocations: 0",
            "a resize: 0 shifts, 100 wide",
            "less motion on the way: false, 0",
            "less motion: 0 shifts, opacity 1"])

    def test_opacity_and_colors(self):
        self.assertEqual(self._run_ui_prog(LOOKS), [
            "at first: 1 true",
            "one frame: true true 1, without a spring true",
            "on the way: true true",
            "at rest: true true 0.5",
            "another theme: true",
            "in one step true true",
            "inside true, at rest true, a bounce goes past true"])

    def test_the_focus_glides_into_view(self):
        self.assertEqual(self._run_ui_prog(LISTS), [
            "one frame: 0", "on the way true, goes on true, at rest 472", "a scroll wins true, 0 shifts", "less motion: 700"])


if __name__ == "__main__":
    unittest.main()
