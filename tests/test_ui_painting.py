"""What the software painter draws, to the byte, and that it works out distances only near an outline."""

import unittest

from test_testing_tools import UI, Programs

PAINTER = """import Library.Core.Bytes.Fnv1a64;
import Library.Core.Collections.Handle;
import Library.Core.Math.Random;
import Library.System.ProcessMetrics;
import Library.UI.Backends.GpuSdfBackend;
import Library.UI.ControlCatalog;
import Library.UI.PixelSurface;
import Library.UI.ThemeCatalog;
import Library.UI.Tree.ControlHost;
import Library.UI.Tree.ViewTree;
import Library.UI.View.View;

Handle<View> place(ControlHost host, Handle<View> parent, ControlKind kind, f64 x, f64 y, f64 w, f64 h) {
	Handle<View> made = host.createNode(kind, "");
	host.tree.setPreferredSize(made, w, h);
	host.tree.setLocalPosition(made, x, y);
	host.appendChild(parent, made);
	return made;
}
"""


class Painting(Programs):
    # The checksums are from the painter that worked out the distance to the outline for every pixel. Positions and
    # sizes are eighths, which no picture's scale turns into whole pixels, and a group is 16 pictures.
    def test_random_shapes_keep_their_pixels(self):
        self.assertEqual(self.lines(PAINTER + """
f64 eighths(PCG32 random, i64 min, i64 max) {
	return f64(random.nextRange(min * 8, max * 8 + 1)) / 8.0;
}

u32 color(PCG32 random) {
	u32 rgb = random.nextU32() & 0xFFFFFF00;
	return random.nextRange(0, 3) == 0 ? rgb | (random.nextU32() & 0xFF) : rgb | 0xFF;
}

RgbaFrame picture(PCG32 random) {
	RgbaFrame made = RgbaFrame.allocate(random.nextRange(1, 9), random.nextRange(1, 9));
	for (i64 y = 0; y < made.height; y += 1) {
		for (i64 x = 0; x < made.width; x += 1) {
			made.setPixelRgba(x, y, color(random));
		}
	}
	return made;
}

void shape(PCG32 random, ControlHost host, Handle<View> parent) {
	Vector<ControlKind> kinds = [ControlKind.Surface, ControlKind.Grid, ControlKind.Grid, ControlKind.Button, ControlKind.Canvas,
		ControlKind.Image, ControlKind.Switch, ControlKind.Slider, ControlKind.ProgressIndicator, ControlKind.Label];
	ControlKind kind = kinds[random.nextRange(0, kinds.length)];
	bool small = random.nextRange(0, 3) == 0;
	f64 w = eighths(random, 0, small ? 6 : 100);
	f64 h = eighths(random, 0, small ? 6 : 80);
	ViewTree tree = host.tree;
	Handle<View> made = place(host, parent, kind, eighths(random, -24, 48), eighths(random, -24, 36), w, h);
	tree.setBackground(made, color(random));
	tree.setForeground(made, color(random));
	tree.setBorderColor(made, color(random));
	Vector<f64> borders = [0.0, 0.0, 0.5, 1.0, 2.25, 9.0];
	tree.setBorderWidth(made, borders[random.nextRange(0, borders.length)]);
	Vector<f64> radii = [0.0, 0.0, 3.0, eighths(random, 0, 12), Math.min(w, h) / 2.0, 200.0];
	tree.setCornerRadius(made, radii[random.nextRange(0, radii.length)]);
	tree.setOpacity(made, random.nextRange(0, 3) == 0 ? random.nextF64() : 1.0);
	tree.setChecked(made, random.nextBool());
	tree.setValue(made, random.nextF64());
	tree.setProgress(made, random.nextF64());
	if (kind == ControlKind.Image) {
		tree.setImage(made, picture(random));
	}
	if (kind == ControlKind.Label || kind == ControlKind.Button) {
		tree.setText(made, "Rec 0:42");
	}
}

void main() {
	PCG32 random = PCG32(7);
	Vector<f64> scales = [1.0, 2.0, 1.5, 0.75, 1.37];
	FrameBuffer into = FrameBuffer();
	for (i64 group = 0; group < 25; group += 1) {
		Fnv1a64 sum = Fnv1a64();
		for (i64 i = 0; i < 16; i += 1) {
			i64 width = random.nextRange(i == 0 ? 1 : 40, 73);
			i64 height = random.nextRange(i == 0 ? 1 : 30, 57);
			GpuSdfBackend painter = GpuSdfBackend(width, height, random.nextBool() ? ThemeMode.Dark : ThemeMode.Light, scales[i % scales.length]);
			ControlHost host = ControlHost(painter, 64);
			host.backingScale = 8.0;
			Handle<View> root = host.createNode(ControlKind.Window, "");
			host.root = root;
			Handle<View> clip = place(host, root, ControlKind.Viewport, eighths(random, -10, 30), eighths(random, -10, 20), eighths(random, 1, 60), eighths(random, 1, 50));
			for (i64 n = 0; n < 8; n += 1) {
				shape(random, host, n % 2 == 0 ? root : clip);
			}
			host.syncFrame(f64(width), f64(height));
			painter.bindScene(host.tree, host.layout);
			painter.captureFrame(into);
			sum.update(into.frame.bytes);
		}
		Console.print(f"{sum.finish()}");
	}
}
""", UI), """
            14608865945161641063 2017019863032692467 6133315323308268885 4676644929898018764 8497157377350064771
            7429107356569100715 4756033491350585767 8550394581359686281 1844122166582656462 7760655038737935620
            2408294271705135123 5721010686733557998 5496612207903190907 6346187092092507248 17123885755271588920
            6392800633159100231 15630285553759988577 432575064078902600 17047907867030620250 17409866157516578939
            16664234725309454803 153597033134173562 1480726088968505888 13784123440545846626 4386658738134240320
        """.split())

    # The square and the 256 columns fill the same pixels, but every pixel of a column is next to an outline. The columns
    # took 1.5 times as long when the painter worked out the distance to the outline for every pixel, and take 17 times
    # as long now.
    def test_the_inside_of_a_shape_costs_no_distances(self):
        [ratio] = self.lines(PAINTER + """
i64 fewest(GpuSdfBackend painter) {
	FrameBuffer into = FrameBuffer();
	i64 fewest = I64_MAX;
	for (i64 i = 0; i < 5; i += 1) {
		i64 start = ProcessMetrics.sample().cpuNanos;
		painter.captureFrame(into);
		fewest = Math.min(fewest, ProcessMetrics.sample().cpuNanos - start);
	}
	return Math.max(1, fewest);
}

i64 painting(i64 shapes, f64 width) {
	GpuSdfBackend painter = GpuSdfBackend(256, 256, ThemeMode.Dark);
	ControlHost host = ControlHost(painter, 1024);
	Handle<View> root = host.createNode(ControlKind.Viewport, "");
	host.root = root;
	for (i64 i = 0; i < shapes; i += 1) {
		host.tree.setBackground(place(host, root, ControlKind.Grid, f64(i) * width, 0.0, width, 256.0), 0x336699FF);
	}
	host.syncFrame(256.0, 256.0);
	painter.bindScene(host.tree, host.layout);
	return fewest(painter);
}

void main() {
	Console.print(f"{f64(painting(256, 1.0)) / f64(painting(1, 256.0))}");
}
""", UI)
        self.assertGreater(float(ratio), 5.0)


if __name__ == "__main__":
    unittest.main()
