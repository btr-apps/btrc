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
