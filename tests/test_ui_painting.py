"""What the software painter draws, to the byte, and that it works out distances only near an outline."""

import unittest

from test_testing_tools import UI, Programs

PAINTER = """import Library.Core.Bytes.Hash;
import Library.Core.Collections.Handle;
import Library.Image.{Color, Image};
import Library.System.ProcessMetrics;
import Library.UI.Backends.DrawnUIBackend;
import Library.UI.ControlCatalog;
import Library.UI.FrameBuffer;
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
    # sizes are eighths, which no picture's scale turns into whole pixels, and a group is 16 pictures. Nine are of 24 December
    # 2026, when images came to be mixed in 32 bits: 69 of all 7,251,448 bytes changed, each by 1.
    # All are new since 25 December 2026, when the background of an image came to be seen through it. Without that the
    # painter still gave the old ones.
    # On 26 December 2026 all but one changed, because a label breaks its text at words, ends it with dots and has no indent.
    # Without the texts of labels, the painter gives the same 25 as before that.
    def test_random_shapes_keep_their_pixels(self):
        self.maxDiff = None
        self.assertEqual(self.lines(PAINTER + """
/// The reference pictures used PCG32. Keep their stream here so changes to the library’s generator leave the scenes alone.
class SceneRandom {
	u64 state = 0;
	u64 increment;

	public SceneRandom(u64 seed, u64 stream = 0xDA3E39CB94B95BDB) {
		self.increment = (stream << 1) | 1;
		self.nextU32();
		self.state += seed;
		self.nextU32();
	}

	public u32 nextU32() {
		u64 old = self.state;
		self.state = old * 6364136223846793005 + self.increment;
		u32 bits = u32(((old >> 18) ^ old) >> 27);
		u32 rotation = u32(old >> 59);
		return (bits >> rotation) | (bits << ((0 - rotation) & 31));
	}

	u64 nextU64() {
		u64 high = u64(self.nextU32());
		u64 low = u64(self.nextU32());
		return (high << 32) | low;
	}

	public bool nextBool() { return (self.nextU32() & 1) != 0; }

	public f64 nextF64() { return f64(self.nextU64() >> 11) * (1.0 / 9007199254740992.0); }

	public i64 nextRange(i64 min, i64 max) {
		u64 span = u64(max) - u64(min);
		u64 threshold = (0 - span) % span;
		u64 value = self.nextU64();
		while (value < threshold) { value = self.nextU64(); }
		return i64(u64(min) + (value % span));
	}
}

f64 eighths(SceneRandom random, i64 min, i64 max) {
	return f64(random.nextRange(min * 8, max * 8 + 1)) / 8.0;
}

Color color(SceneRandom random) {
	Color rgb = Color.hex(random.nextU32());
	return rgb.withAlpha(random.nextRange(0, 3) == 0 ? u8(random.nextU32() & 0xFF) : 255);
}

Image picture(SceneRandom random) {
	Image made = Image.allocate(random.nextRange(1, 9), random.nextRange(1, 9));
	for (i64 y = 0; y < made.height; y += 1) {
		for (i64 x = 0; x < made.width; x += 1) {
			made.setColorAt(x, y, color(random));
		}
	}
	return made;
}

void shape(SceneRandom random, ControlHost host, Handle<View> parent) {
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
	SceneRandom random = SceneRandom(7);
	Vector<f64> scales = [1.0, 2.0, 1.5, 0.75, 1.37];
	FrameBuffer into = FrameBuffer();
	for (i64 group = 0; group < 25; group += 1) {
		Hash sum = Hash();
		for (i64 i = 0; i < 16; i += 1) {
			i64 width = random.nextRange(i == 0 ? 1 : 40, 73);
			i64 height = random.nextRange(i == 0 ? 1 : 30, 57);
			DrawnUIBackend painter = DrawnUIBackend(width, height, random.nextBool() ? ThemeMode.Dark : ThemeMode.Light, scales[i % scales.length]);
			ControlHost host = ControlHost(painter, 64);
			host.backingScale = 8.0;
			Handle<View> root = host.createNode(ControlKind.Window, "");
			host.root = root;
			Handle<View> clip = place(host, root, ControlKind.Viewport, eighths(random, -10, 30), eighths(random, -10, 20), eighths(random, 1, 60), eighths(random, 1, 50));
			// Every kind of node had these corners when the checksums were made.
			host.tree.setCornerRadius(root, 6.0);
			host.tree.setCornerRadius(clip, 6.0);
			for (i64 n = 0; n < 8; n += 1) {
				shape(random, host, n % 2 == 0 ? root : clip);
			}
			host.syncFrame(f64(width), f64(height));
			painter.bindScene(host.tree, host.layout);
			painter.captureFrame(into);
			sum.addBytes(into.copy().bytes);
		}
		Console.print(f"{sum.value}");
	}
}
""", UI), """
            4789081752779900012 16919982500293023702 2552061855809284648 6437997376846754181 1422775923912954371
            17880542738625241703 5878602529781347598 3791645011280333611 13159161190154770270 9711884697744143147
            7070362396792777371 10187757873714356523 10082232816259161163 3712000506400529796 646298569187185721
            5700658123850466376 7419054053668630249 11236463958262362521 1029006528015023830 3923501191661219486
            12648828761426965946 12939329278720703528 16042696198777418927 9974477052944293140 2266623349892103719
        """.split())

    # The square and the 256 columns fill the same pixels, but every pixel of a column is next to an outline. The columns
    # took 1.5 times as long when the painter worked out the distance to the outline for every pixel, and take 17 times
    # as long now.
    def test_the_inside_of_a_shape_costs_no_distances(self):
        [ratio] = self.lines(PAINTER + """
i64 fewest(DrawnUIBackend painter) {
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
	DrawnUIBackend painter = DrawnUIBackend(256, 256, ThemeMode.Dark);
	ControlHost host = ControlHost(painter, 1024);
	Handle<View> root = host.createNode(ControlKind.Viewport, "");
	host.root = root;
	for (i64 i = 0; i < shapes; i += 1) {
		host.tree.setBackground(place(host, root, ControlKind.Grid, f64(i) * width, 0.0, width, 256.0), Color.hex(0x336699FF));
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
