package dev.btrc.shim;

import android.graphics.Rect;
import android.os.SystemClock;
import android.text.TextUtils;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.inspector.WindowInspector;
import java.util.function.Predicate;

/** Test-only. Dispatch inside the case's activity, or its focused popup.
 * A target awaiting layout may be retried. A dispatched event never is. */
public final class CompositeAction {
    private CompositeAction() {}

    public static int send(String title, String action, double x, double y) {
        return Shim.onUi(() -> act(title, action, x, y));
    }

    private static View find(View view, Predicate<View> matches) {
        if (!view.isShown()) {
            return null;
        }
        if (matches.test(view)) {
            return view;
        }
        if (view instanceof ViewGroup) {
            ViewGroup group = (ViewGroup) view;
            for (int index = 0; index < group.getChildCount(); index++) {
                View child = find(group.getChildAt(index), matches);
                if (child != null) {
                    return child;
                }
            }
        }
        return null;
    }

    private static boolean ready(View view) {
        return view != null && view.isAttachedToWindow() && view.isShown()
                && view.isLaidOut() && !view.isLayoutRequested();
    }

    @SuppressWarnings("deprecation")
    private static boolean named(View view, String label) {
        AccessibilityNodeInfo node = view.createAccessibilityNodeInfo();
        try {
            return TextUtils.equals(label, node.getText()) || TextUtils.equals(label, node.getContentDescription());
        } finally {
            node.recycle();
        }
    }

    @SuppressWarnings("deprecation")
    private static int button(View parent, String label, boolean verify) {
        View item = find(parent, view -> view.isClickable() && named(view, label));
        if (!ready(item)) {
            return 0;
        }
        AccessibilityNodeInfo node = item.createAccessibilityNodeInfo();
        try {
            if (!node.isEnabled() || !node.isClickable() || !node.isVisibleToUser()) {
                return -1;
            }
            if (label.equals("Pin") && (!node.isCheckable() || node.isChecked() == verify)) {
                return -1;
            }
            if (label.equals("One") && (node.isSelected() != verify || node.getCollectionItemInfo() == null
                    || node.getCollectionItemInfo().getColumnIndex() != 0)) {
                return -1;
            }
        } finally {
            node.recycle();
        }
        return verify ? 1 : tap(item);
    }

    private static int tap(View item) {
        Rect visible = new Rect();
        if (!ready(item) || !item.getLocalVisibleRect(visible)) {
            return 0;
        }
        int minimum = Shim.pixels(48);
        if (visible.width() < minimum || visible.height() < minimum) {
            return -1;
        }
        return touch(item, visible.exactCenterX(), visible.exactCenterY());
    }

    private static int touch(View target, float x, float y) {
        int[] origin = new int[2];
        target.getLocationInWindow(origin);
        MotionEvent.PointerProperties[] ids = {new MotionEvent.PointerProperties()};
        ids[0].id = 0;
        ids[0].toolType = MotionEvent.TOOL_TYPE_FINGER;
        MotionEvent.PointerCoords[] where = {new MotionEvent.PointerCoords()};
        where[0].x = origin[0] + x;
        where[0].y = origin[1] + y;
        where[0].pressure = 1;
        where[0].size = 0.1f;
        long down = SystemClock.uptimeMillis();
        for (int action : new int[]{MotionEvent.ACTION_DOWN, MotionEvent.ACTION_UP}) {
            MotionEvent event = MotionEvent.obtain(down, SystemClock.uptimeMillis(), action, 1, ids, where,
                    0, 0, 1, 1, 1, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
            try {
                // Plain panels observe the pointer even if no framework child consumes it.
                Shim.activity().dispatchTouchEvent(event);
            } finally {
                event.recycle();
            }
        }
        return 1;
    }

    private static int key(Shim.Window window, Class<?> owner, int code) {
        // WindowInspector enumerates this process only. Require the actual
        // composite host in a focused root owned by this exact window.
        for (View root : WindowInspector.getGlobalWindowViews()) {
            if (!ready(root) || !root.hasWindowFocus() || root == window.getRootView()) {
                continue;
            }
            View content = find(root, view -> view instanceof ShimViews.Host
                    && owner.isInstance(((ShimViews.Host) view).owner.composite)
                    && ((ShimViews.Host) view).window() == window);
            if (ready(content)) {
                boolean down = root.dispatchKeyEvent(new KeyEvent(KeyEvent.ACTION_DOWN, code));
                boolean up = root.dispatchKeyEvent(new KeyEvent(KeyEvent.ACTION_UP, code));
                return down && up ? 1 : -1;
            }
        }
        return 0;
    }

    private static int act(String title, String action, double x, double y) {
        Shim.Window window = Shim.topWindow();
        if (!ready(window) || window != Shim.screenWindow() || !title.equals(window.title)) {
            return 0;
        }
        if (title.equals("conformance composite.dialog") && action.equals("Return")) {
            return key(window, ShimViews.ContentDialog.class, KeyEvent.KEYCODE_ENTER);
        }
        if (title.equals("conformance composite.popover") && action.equals("Escape")) {
            return key(window, ShimViews.Popover.class, KeyEvent.KEYCODE_ESCAPE);
        }
        if (!window.hasWindowFocus()) {
            return 0;
        }
        if (title.equals("conformance composite.toolbar")) {
            ShimViews.Bar bar = ShimViews.bars.get(window.id);
            if (bar == null || !ready(bar.strip)) {
                return 0;
            }
            switch (action) {
                case "Go": return button(bar.strip, "Go", false);
                case "Pin": return button(bar.strip, "Pin", false);
                case "unpin": return button(bar.strip, "Pin", true);
                default: return -1;
            }
        }
        if (title.equals("conformance composite.table") && action.equals("row")) {
            ShimTable table = (ShimTable) find(window, view -> view instanceof ShimTable);
            if (table == null || !ready(table.list) || table.list.getFirstVisiblePosition() != 0) {
                return 0;
            }
            View row = table.list.getChildAt(0);
            if (!ready(row) || find(row, view -> named(view, "name 0")) == null) {
                return 0;
            }
            return tap(row);
        }
        if (title.equals("conformance composite.tabs") && (action.equals("One") || action.equals("selected"))) {
            View tabs = find(window, view -> view instanceof ShimTabs);
            return ready(tabs) ? button(tabs, "One", action.equals("selected")) : 0;
        }
        if (action.equals("panel") && (title.equals("conformance composite.tabs") || title.equals("conformance composite.split"))) {
            int left = Shim.pixels(x);
            int top = Shim.pixels(y);
            return left >= 0 && top >= 0 && left < window.getWidth() && top < window.getHeight()
                    ? touch(window, left, top) : -1;
        }
        return -1;
    }
}
