/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.content.res.ColorStateList;
import android.graphics.Canvas;
import android.graphics.ColorFilter;
import android.graphics.Paint;
import android.graphics.Path;
import android.graphics.PixelFormat;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;
import java.util.ArrayList;
import java.util.HashMap;

/**
 * A symbol of BTRC's set, drawn from its bundled drawing (Library.UI.Icons):
 * Android has no symbol set an application can read. The drawing is an SVG
 * document on a 24 unit grid in `currentColor`, which is the tint here, as it
 * is a menu or a button's icon. The subset read is what the drawings use:
 * path, circle, ellipse, rect, line, polyline, polygon and g, filled or
 * stroked in the current colour.
 */
final class ShimSymbol extends Drawable {
    /* The program's drawings by name, parsed once; null for a name without one. */
    private static final HashMap<String, Shapes> parsed = new HashMap<>();

    /** The drawing of `name` from the C table (SymbolDrawings.c); null when it has none. */
    static native String drawing(String name);

    /** A drawable of `name` at `sizePoints` points, or null when the name has no drawing. */
    static ShimSymbol of(String name, double sizePoints) {
        if (name == null || name.isEmpty()) {
            return null;
        }
        Shapes shapes;
        if (parsed.containsKey(name)) {
            shapes = parsed.get(name);
        } else {
            String svg = drawing(name);
            shapes = svg == null ? null : Shapes.parse(svg);
            parsed.put(name, shapes);
        }
        return shapes == null ? null : new ShimSymbol(shapes, Shim.pixels(sizePoints));
    }

    private final Shapes shapes;
    private final int size;
    private final Paint paint = new Paint(Paint.ANTI_ALIAS_FLAG);
    private ColorStateList tint;
    private int color = 0xFF000000;

    private ShimSymbol(Shapes shapes, int size) {
        this.shapes = shapes;
        this.size = size;
        paint.setStrokeCap(Paint.Cap.ROUND);
        paint.setStrokeJoin(Paint.Join.ROUND);
    }

    @Override
    public int getIntrinsicWidth() {
        return size;
    }

    @Override
    public int getIntrinsicHeight() {
        return size;
    }

    @Override
    public void setTintList(ColorStateList tint) {
        this.tint = tint;
        onStateChange(getState());
        invalidateSelf();
    }

    @Override
    public boolean isStateful() {
        return tint != null && tint.isStateful();
    }

    @Override
    protected boolean onStateChange(int[] state) {
        int next = tint == null ? color : tint.getColorForState(state, tint.getDefaultColor());
        if (next == color) {
            return false;
        }
        color = next;
        return true;
    }

    @Override
    public void draw(Canvas canvas) {
        RectF bounds = new RectF(getBounds());
        float scale = Math.min(bounds.width(), bounds.height()) / 24.0f;
        int saved = canvas.save();
        canvas.translate(bounds.centerX() - 12.0f * scale, bounds.centerY() - 12.0f * scale);
        canvas.scale(scale, scale);
        paint.setColor(color);
        paint.setAlpha(Math.round((color >>> 24) * alpha / 255.0f));
        for (Shape shape : shapes.list) {
            if (shape.fill) {
                paint.setStyle(Paint.Style.FILL);
                canvas.drawPath(shape.path, paint);
            }
            if (shape.stroke) {
                paint.setStyle(Paint.Style.STROKE);
                paint.setStrokeWidth(shape.width);
                canvas.drawPath(shape.path, paint);
            }
        }
        canvas.restoreToCount(saved);
    }

    private int alpha = 255;

    @Override
    public void setAlpha(int alpha) {
        this.alpha = alpha;
        invalidateSelf();
    }

    @Override
    public int getAlpha() {
        return alpha;
    }

    @Override
    public void setColorFilter(ColorFilter filter) {
        paint.setColorFilter(filter);
        invalidateSelf();
    }

    @Override
    @SuppressWarnings("deprecation")
    public int getOpacity() {
        return PixelFormat.TRANSLUCENT;
    }

    private static final class Shape {
        final Path path;
        final boolean fill;
        final boolean stroke;
        final float width;

        Shape(Path path, boolean fill, boolean stroke, float width) {
            this.path = path;
            this.fill = fill;
            this.stroke = stroke;
            this.width = width;
        }
    }

    /** A drawing's shapes, parsed from its SVG. */
    private static final class Shapes {
        final ArrayList<Shape> list = new ArrayList<>();

        static Shapes parse(String svg) {
            Shapes shapes = new Shapes();
            ArrayList<HashMap<String, String>> groups = new ArrayList<>();
            int at = 0;
            while (true) {
                int open = svg.indexOf('<', at);
                if (open < 0) {
                    break;
                }
                int close = svg.indexOf('>', open);
                if (close < 0) {
                    break;
                }
                String tag = svg.substring(open + 1, close);
                at = close + 1;
                if (tag.startsWith("/")) {
                    if (!groups.isEmpty()) {
                        groups.remove(groups.size() - 1);
                    }
                    continue;
                }
                boolean empty = tag.endsWith("/");
                if (empty) {
                    tag = tag.substring(0, tag.length() - 1);
                }
                int space = tag.indexOf(' ');
                String name = space < 0 ? tag : tag.substring(0, space);
                HashMap<String, String> attributes = attributes(space < 0 ? "" : tag.substring(space));
                HashMap<String, String> inherited = new HashMap<>();
                for (HashMap<String, String> group : groups) {
                    inherited.putAll(group);
                }
                if (name.equals("svg") || name.equals("g")) {
                    HashMap<String, String> style = new HashMap<>();
                    for (String key : new String[] {"fill", "stroke", "stroke-width"}) {
                        if (attributes.containsKey(key)) {
                            style.put(key, attributes.get(key));
                        }
                    }
                    if (!empty) {
                        groups.add(style);
                    }
                    continue;
                }
                inherited.putAll(attributes);
                Path path = shape(name, attributes);
                if (path == null) {
                    continue;
                }
                boolean fill = "currentColor".equals(inherited.get("fill"));
                boolean stroke = "currentColor".equals(inherited.get("stroke"));
                float width = number(inherited.get("stroke-width"), 2.0f);
                shapes.list.add(new Shape(path, fill, stroke, width));
            }
            return shapes;
        }

        private static HashMap<String, String> attributes(String text) {
            HashMap<String, String> found = new HashMap<>();
            int at = 0;
            while (true) {
                int equals = text.indexOf('=', at);
                if (equals < 0) {
                    break;
                }
                String key = text.substring(at, equals).trim();
                char quote = text.charAt(equals + 1);
                int end = text.indexOf(quote, equals + 2);
                if (end < 0) {
                    break;
                }
                found.put(key, text.substring(equals + 2, end));
                at = end + 1;
            }
            return found;
        }

        private static float number(String text, float otherwise) {
            if (text == null) {
                return otherwise;
            }
            try {
                return Float.parseFloat(text);
            } catch (NumberFormatException error) {
                return otherwise;
            }
        }

        private static Path shape(String name, HashMap<String, String> a) {
            Path path = new Path();
            switch (name) {
                case "path":
                    PathData.parse(a.get("d"), path);
                    return path;
                case "circle": {
                    float r = number(a.get("r"), 0.0f);
                    path.addCircle(number(a.get("cx"), 0.0f), number(a.get("cy"), 0.0f), r, Path.Direction.CW);
                    return path;
                }
                case "ellipse": {
                    float cx = number(a.get("cx"), 0.0f);
                    float cy = number(a.get("cy"), 0.0f);
                    float rx = number(a.get("rx"), 0.0f);
                    float ry = number(a.get("ry"), 0.0f);
                    path.addOval(new RectF(cx - rx, cy - ry, cx + rx, cy + ry), Path.Direction.CW);
                    return path;
                }
                case "rect": {
                    float x = number(a.get("x"), 0.0f);
                    float y = number(a.get("y"), 0.0f);
                    float rx = number(a.get("rx"), number(a.get("ry"), 0.0f));
                    path.addRoundRect(new RectF(x, y, x + number(a.get("width"), 0.0f), y + number(a.get("height"), 0.0f)), rx, rx, Path.Direction.CW);
                    return path;
                }
                case "line":
                    path.moveTo(number(a.get("x1"), 0.0f), number(a.get("y1"), 0.0f));
                    path.lineTo(number(a.get("x2"), 0.0f), number(a.get("y2"), 0.0f));
                    return path;
                case "polyline":
                case "polygon": {
                    String[] values = a.getOrDefault("points", "").trim().split("[\\s,]+");
                    for (int index = 0; index + 1 < values.length; index += 2) {
                        float x = number(values[index], 0.0f);
                        float y = number(values[index + 1], 0.0f);
                        if (index == 0) {
                            path.moveTo(x, y);
                        } else {
                            path.lineTo(x, y);
                        }
                    }
                    if (name.equals("polygon")) {
                        path.close();
                    }
                    return path;
                }
                default:
                    return null;
            }
        }
    }

    /** SVG path data: M, L, H, V, C, S, Q, T, A and Z, absolute and relative. */
    private static final class PathData {
        private final String text;
        private int at;

        private PathData(String text) {
            this.text = text;
        }

        static void parse(String data, Path path) {
            if (data == null) {
                return;
            }
            PathData reader = new PathData(data);
            float x = 0, y = 0, startX = 0, startY = 0, controlX = 0, controlY = 0;
            char command = ' ';
            char previous = ' ';
            while (true) {
                reader.skip();
                if (reader.at >= data.length()) {
                    break;
                }
                char next = data.charAt(reader.at);
                if (Character.isLetter(next)) {
                    command = next;
                    reader.at++;
                } else if (command == 'M') {
                    command = 'L';
                } else if (command == 'm') {
                    command = 'l';
                }
                boolean relative = Character.isLowerCase(command);
                float baseX = relative ? x : 0;
                float baseY = relative ? y : 0;
                switch (Character.toUpperCase(command)) {
                    case 'M':
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.moveTo(x, y);
                        startX = x;
                        startY = y;
                        break;
                    case 'L':
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.lineTo(x, y);
                        break;
                    case 'H':
                        x = baseX + reader.number();
                        path.lineTo(x, y);
                        break;
                    case 'V':
                        y = baseY + reader.number();
                        path.lineTo(x, y);
                        break;
                    case 'C': {
                        float x1 = baseX + reader.number(), y1 = baseY + reader.number();
                        float x2 = baseX + reader.number(), y2 = baseY + reader.number();
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.cubicTo(x1, y1, x2, y2, x, y);
                        controlX = x2;
                        controlY = y2;
                        break;
                    }
                    case 'S': {
                        boolean follows = "CcSs".indexOf(previous) >= 0;
                        float x1 = follows ? 2 * x - controlX : x, y1 = follows ? 2 * y - controlY : y;
                        float x2 = baseX + reader.number(), y2 = baseY + reader.number();
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.cubicTo(x1, y1, x2, y2, x, y);
                        controlX = x2;
                        controlY = y2;
                        break;
                    }
                    case 'Q': {
                        float x1 = baseX + reader.number(), y1 = baseY + reader.number();
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.quadTo(x1, y1, x, y);
                        controlX = x1;
                        controlY = y1;
                        break;
                    }
                    case 'T': {
                        boolean follows = "QqTt".indexOf(previous) >= 0;
                        float x1 = follows ? 2 * x - controlX : x, y1 = follows ? 2 * y - controlY : y;
                        x = baseX + reader.number();
                        y = baseY + reader.number();
                        path.quadTo(x1, y1, x, y);
                        controlX = x1;
                        controlY = y1;
                        break;
                    }
                    case 'A': {
                        float rx = reader.number(), ry = reader.number();
                        reader.number();
                        boolean large = reader.flag();
                        boolean sweep = reader.flag();
                        float toX = baseX + reader.number(), toY = baseY + reader.number();
                        arc(path, x, y, toX, toY, rx, ry, large, sweep);
                        x = toX;
                        y = toY;
                        break;
                    }
                    case 'Z':
                        path.close();
                        x = startX;
                        y = startY;
                        break;
                    default:
                        return;
                }
                previous = command;
            }
        }

        /* An arc without rotation, endpoint form to centre form (SVG 1.1, F.6.5). */
        private static void arc(Path path, float x1, float y1, float x2, float y2, float rx, float ry, boolean large, boolean sweep) {
            if (rx == 0 || ry == 0) {
                path.lineTo(x2, y2);
                return;
            }
            rx = Math.abs(rx);
            ry = Math.abs(ry);
            double dx = (x1 - x2) / 2.0, dy = (y1 - y2) / 2.0;
            double lambda = (dx * dx) / (rx * rx) + (dy * dy) / (ry * ry);
            if (lambda > 1) {
                rx *= (float) Math.sqrt(lambda);
                ry *= (float) Math.sqrt(lambda);
            }
            double numerator = rx * rx * ry * ry - rx * rx * dy * dy - ry * ry * dx * dx;
            double denominator = rx * rx * dy * dy + ry * ry * dx * dx;
            double factor = Math.sqrt(Math.max(0, numerator / denominator)) * (large == sweep ? -1 : 1);
            double cx1 = factor * rx * dy / ry, cy1 = -factor * ry * dx / rx;
            double cx = cx1 + (x1 + x2) / 2.0, cy = cy1 + (y1 + y2) / 2.0;
            double start = Math.atan2((dy - cy1) / ry, (dx - cx1) / rx);
            double end = Math.atan2((-dy - cy1) / ry, (-dx - cx1) / rx);
            double extent = end - start;
            if (sweep && extent < 0) {
                extent += 2 * Math.PI;
            } else if (!sweep && extent > 0) {
                extent -= 2 * Math.PI;
            }
            path.arcTo(new RectF((float) (cx - rx), (float) (cy - ry), (float) (cx + rx), (float) (cy + ry)), (float) Math.toDegrees(start), (float) Math.toDegrees(extent), false);
        }

        private void skip() {
            while (at < text.length() && (Character.isWhitespace(text.charAt(at)) || text.charAt(at) == ',')) {
                at++;
            }
        }

        private boolean flag() {
            skip();
            boolean set = at < text.length() && text.charAt(at) == '1';
            at++;
            return set;
        }

        private float number() {
            skip();
            int begin = at;
            if (at < text.length() && (text.charAt(at) == '-' || text.charAt(at) == '+')) {
                at++;
            }
            boolean dot = false;
            boolean exponent = false;
            while (at < text.length()) {
                char next = text.charAt(at);
                if (Character.isDigit(next)) {
                    at++;
                } else if (next == '.' && !dot && !exponent) {
                    dot = true;
                    at++;
                } else if ((next == 'e' || next == 'E') && !exponent) {
                    exponent = true;
                    at++;
                    if (at < text.length() && (text.charAt(at) == '-' || text.charAt(at) == '+')) {
                        at++;
                    }
                } else {
                    break;
                }
            }
            if (begin == at) {
                at++;
                return 0;
            }
            return Float.parseFloat(text.substring(begin, at));
        }
    }
}
