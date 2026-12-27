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
    "public Person person { get => Person(); }", "public Person person { get => Person(lessMotion = self.isCalm); }").replace(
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


class Motion(test_stdlib_ui.UiProgram):
    packages = (*test_stdlib_ui.UI_DEPS, "Library.Testing")


if __name__ == "__main__":
    unittest.main()
