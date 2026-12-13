package dev.btrc.shim;

import android.app.AlertDialog;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.FrameMetrics;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.widget.ActionMenuView;
import android.widget.ListView;
import android.widget.Toolbar;

/**
 * Touches the composite views as a person does, through the windows' own
 * dispatch on the UI thread, and checks what the framework shows. Each step
 * answers null when it holds, or what went wrong.
 */
public final class CompositeTouches {
    private CompositeTouches() {}

    /* The frames drawn while the table flings, and how many missed their deadline. */
    private static volatile int frames;
    private static volatile int janky;
    private static volatile long worstNanos;
    /* The app's own share of each frame (input, animation, layout and recording the drawing), against 120 Hz's 8.33 ms. */
    private static volatile long worstUiNanos;
    private static volatile long uiNanos;
    private static volatile int uiOver120;
    private static HandlerThread metricsThread;
    private static android.view.Window.OnFrameMetricsAvailableListener listener;
    private static volatile String summary = "";

    private static double dp(int pixels) {
        return Shim.points(pixels);
    }

    private static MotionEvent touch(int action, long down, long at, float x, float y) {
        MotionEvent.PointerProperties[] ids = {new MotionEvent.PointerProperties()};
        ids[0].id = 0;
        ids[0].toolType = MotionEvent.TOOL_TYPE_FINGER;
        MotionEvent.PointerCoords[] where = {new MotionEvent.PointerCoords()};
        where[0].x = x;
        where[0].y = y;
        where[0].pressure = 1;
        where[0].size = 0.1f;
        return MotionEvent.obtain(down, at, action, 1, ids, where, 0, 0, 1, 1, 1, 0, InputDevice.SOURCE_TOUCHSCREEN, 0);
    }

    private static void send(View root, MotionEvent event) {
        try {
            root.dispatchTouchEvent(event);
        } finally {
            event.recycle();
        }
    }

    /* A tap on the middle of `view`, delivered to the root of the window it is in. */
    private static String tap(View view, String what) {
        if (view == null || !view.isShown()) {
            return what + " is not shown";
        }
        int[] at = new int[2];
        view.getLocationInWindow(at);
        float x = at[0] + view.getWidth() / 2.0f;
        float y = at[1] + view.getHeight() / 2.0f;
        View root = view.getRootView();
        long down = SystemClock.uptimeMillis();
        send(root, touch(MotionEvent.ACTION_DOWN, down, down, x, y));
        send(root, touch(MotionEvent.ACTION_UP, down, down + 40, x, y));
        return null;
    }

    /* A drag in `steps` moves over `millis`, as one gesture. */
    private static void drag(View root, float fromX, float fromY, float toX, float toY, int steps, long millis) {
        long down = SystemClock.uptimeMillis();
        send(root, touch(MotionEvent.ACTION_DOWN, down, down, fromX, fromY));
        for (int step = 1; step <= steps; step++) {
            float t = step / (float) steps;
            send(root, touch(MotionEvent.ACTION_MOVE, down, down + millis * step / steps, fromX + (toX - fromX) * t, fromY + (toY - fromY) * t));
        }
        send(root, touch(MotionEvent.ACTION_UP, down, down + millis, toX, toY));
    }

    private static String atLeastTarget(View view, String what) {
        if (view == null) {
            return what + " is missing";
        }
        if (dp(view.getWidth()) < 47.5 || dp(view.getHeight()) < 47.5) {
            return what + " is " + dp(view.getWidth()) + " x " + dp(view.getHeight()) + " points, under the 48 point target";
        }
        return null;
    }

    private static View actionItem(Toolbar toolbar, String label) {
        for (int child = 0; child < toolbar.getChildCount(); child++) {
            if (toolbar.getChildAt(child) instanceof ActionMenuView) {
                ActionMenuView menu = (ActionMenuView) toolbar.getChildAt(child);
                for (int index = 0; index < menu.getChildCount(); index++) {
                    View item = menu.getChildAt(index);
                    if (label.contentEquals(String.valueOf(item.getContentDescription()))) {
                        return item;
                    }
                }
            }
        }
        return null;
    }

    private static ShimTable.RowView rowView(ShimTable table, int row) {
        ListView list = table.list;
        int index = row - list.getFirstVisiblePosition();
        if (index < 0 || index >= list.getChildCount()) {
            return null;
        }
        View view = list.getChildAt(index);
        return view instanceof ShimTable.RowView ? (ShimTable.RowView) view : null;
    }

    private static <T> T composite(int handle, Class<T> kind) {
        Shim.Control control = Shim.controlOf(handle);
        return control != null && kind.isInstance(control.composite) ? kind.cast(control.composite) : null;
    }

    /** Step `step`; `handles` are the toolbar, split, table, tabs, popover and dialog. */
    public static String step(final int step, final int[] handles) {
        return Shim.onUi(() -> run(step, handles));
    }

    private static String run(int step, int[] handles) {
        ShimViews.Bar bar = composite(handles[0], ShimViews.Bar.class);
        ShimSplit split = composite(handles[1], ShimSplit.class);
        ShimTable table = composite(handles[2], ShimTable.class);
        ShimTabs tabs = composite(handles[3], ShimTabs.class);
        ShimViews.Popover popover = composite(handles[4], ShimViews.Popover.class);
        ShimViews.ContentDialog dialog = composite(handles[5], ShimViews.ContentDialog.class);
        if (bar == null || split == null || table == null || tabs == null || popover == null || dialog == null) {
            return "a composite view is missing";
        }
        switch (step) {
            case 0: {
                /* What is on the screen is the framework's own widgets, at the platform's target sizes. */
                if (!(bar.toolbar instanceof Toolbar) || !bar.toolbar.isShown()) {
                    return "the toolbar is not a shown android.widget.Toolbar";
                }
                if (!"Composites".contentEquals(bar.toolbar.getTitle())) {
                    return "the toolbar's title is " + bar.toolbar.getTitle();
                }
                if (!(table.list instanceof ListView) || table.list.getChildCount() == 0) {
                    return "the table shows no rows";
                }
                String problem = atLeastTarget(bar.toggles.get(2), "the sidebar toggle");
                if (problem == null) problem = atLeastTarget(actionItem(bar.toolbar, "Add"), "the Add button");
                if (problem == null) problem = atLeastTarget(table.list.getChildAt(0), "a table row");
                if (problem == null) problem = atLeastTarget(tabs.closeButton(1), "a tab's close button");
                if (problem == null) problem = atLeastTarget(tabs.addButton(), "the add tab button");
                if (problem == null) problem = atLeastTarget(tabs.tabView(2), "a tab");
                return problem;
            }
            case 1:
                return tap(actionItem(bar.toolbar, "Add"), "the Add button");
            case 2:
                return tap(bar.toggles.get(2), "the sidebar toggle");
            case 3: {
                for (int row = 0; row < 8; row++) {
                    ShimTable.RowView view = rowView(table, row);
                    if (view == null || !("Row " + row).equals(view.boundText(0))) {
                        return "row " + row + " shows " + (view == null ? "nothing" : view.boundText(0));
                    }
                }
                return tap(rowView(table, 3), "row 3");
            }
            case 4: {
                ShimTable.RowView view = rowView(table, 1);
                return tap(view == null ? null : view.cell(1), "row 1's check box");
            }
            case 5: {
                /* A swipe in from the leading edge opens the sidebar over the content. */
                View root = split.getRootView();
                int[] at = new int[2];
                split.getLocationInWindow(at);
                float y = at[1] + split.getHeight() * 0.6f;
                drag(root, at[0] + 4, y, at[0] + split.getWidth() * 0.7f, y, 10, 160);
                return null;
            }
            case 6: {
                ListView navigation = split.navigation();
                if (navigation == null || !navigation.isShown()) {
                    return "the sidebar's navigation is not shown";
                }
                for (int index = 0; index < navigation.getChildCount(); index++) {
                    View item = navigation.getChildAt(index);
                    if (navigation.getAdapter().isEnabled(navigation.getFirstVisiblePosition() + index)) {
                        String problem = atLeastTarget(item, "a navigation item");
                        return problem != null ? problem : tap(item, "a navigation item");
                    }
                }
                return "the navigation has no items";
            }
            case 7:
                return tap(tabs.tabView(2), "tab 2");
            case 8:
                return tap(tabs.closeButton(1), "tab 1's close button");
            case 9:
                return tap(tabs.addButton(), "the add tab button");
            case 10: {
                if (!popover.popup.isShowing()) {
                    return "the popover's PopupWindow is not showing";
                }
                /* A touch outside the popover dismisses it. */
                View root = popover.frame.getRootView();
                long down = SystemClock.uptimeMillis();
                send(root, touch(MotionEvent.ACTION_DOWN, down, down, -20, -20));
                return null;
            }
            case 11: {
                AlertDialog alert = dialog.dialog;
                if (!alert.isShowing()) {
                    return "the AlertDialog is not showing";
                }
                if (alert.getButton(AlertDialog.BUTTON_NEUTRAL).getVisibility() == View.VISIBLE) {
                    return "the dialog shows a secondary button it was not given";
                }
                String problem = atLeastTarget(alert.getButton(AlertDialog.BUTTON_POSITIVE), "the dialog's primary button");
                return problem != null ? problem : tap(alert.getButton(AlertDialog.BUTTON_POSITIVE), "the dialog's primary button");
            }
            case 12:
                return fling(table);
            case 13:
                return bound(table);
            case 14:
                return selection(table);
            default:
                return "no step " + step;
        }
    }

    @SuppressWarnings("deprecation")
    private static boolean selected(View row) {
        AccessibilityNodeInfo info = row.createAccessibilityNodeInfo();
        try {
            return info.isSelected();
        } finally {
            info.recycle();
        }
    }

    private static String selection(ShimTable table) {
        int binds = table.binds;
        ShimTable.RowView first = (ShimTable.RowView) table.list.getChildAt(0);
        if (first == null) {
            return "the table has no visible row";
        }
        table.setSelection(first.row, 1, false);
        if (!selected(first) || table.selected(0) != first.row) {
            return "the selected row is not exposed to accessibility";
        }
        table.setSelection(0, 0, false);
        if (selected(first) || table.selected(0) != -1) {
            return "a cleared selection still exposes a selected row";
        }
        int count = 4096;
        int start = table.list.getCount() - count;
        table.setSelection(start, count, false);
        for (int index = 0; index < count; index++) {
            if (table.selected(index) != start + index) {
                return "incorrect selected row at " + index;
            }
        }
        if (table.selected(count) != -1 || table.selected(17) != start + 17 || table.selected(3) != start + 3) {
            return "out-of-order selection lookup failed";
        }
        table.setSelection(0, 1, true);
        if (table.selected(4) != start + 3 || table.selectedCount() != count + 1) {
            return "selection lookup reused an index after inserting a row";
        }
        return table.binds == binds ? null : "a selection change rebound table data";
    }

    /* A fast swipe up the table, with the frames it draws counted. */
    private static String fling(ShimTable table) {
        android.view.Window window = ((ShimActivity) Shim.context()).getWindow();
        if (listener == null) {
            metricsThread = new HandlerThread("frame metrics");
            metricsThread.start();
            listener = (seen, metrics, dropped) -> {
                long total = metrics.getMetric(FrameMetrics.TOTAL_DURATION);
                long deadline = Build.VERSION.SDK_INT >= 31 ? metrics.getMetric(FrameMetrics.DEADLINE) : (long) (1.0e9 / refreshRate());
                frames++;
                if (total > deadline) {
                    janky++;
                }
                if (total > worstNanos) {
                    worstNanos = total;
                }
                long ui = metrics.getMetric(FrameMetrics.INPUT_HANDLING_DURATION) + metrics.getMetric(FrameMetrics.ANIMATION_DURATION)
                    + metrics.getMetric(FrameMetrics.LAYOUT_MEASURE_DURATION) + metrics.getMetric(FrameMetrics.DRAW_DURATION);
                uiNanos += ui;
                if (ui > 8_333_333L) {
                    uiOver120++;
                }
                if (ui > worstUiNanos) {
                    worstUiNanos = ui;
                }
            };
        }
        frames = 0;
        janky = 0;
        worstNanos = 0;
        worstUiNanos = 0;
        uiNanos = 0;
        uiOver120 = 0;
        table.binds = 0;
        window.addOnFrameMetricsAvailableListener(listener, new Handler(metricsThread.getLooper()));
        int[] at = new int[2];
        table.list.getLocationInWindow(at);
        float x = at[0] + table.list.getWidth() / 2.0f;
        float bottom = at[1] + table.list.getHeight() * 0.85f;
        float top = at[1] + table.list.getHeight() * 0.15f;
        drag(table.list.getRootView(), x, bottom, x, top, 6, 60);
        return null;
    }

    @SuppressWarnings("deprecation")
    private static double refreshRate() {
        ShimActivity activity = (ShimActivity) Shim.context();
        android.view.Display display = android.os.Build.VERSION.SDK_INT >= 30
            ? activity.getDisplay()
            : activity.getWindowManager().getDefaultDisplay();
        return display.getRefreshRate();
    }

    /* After the fling: the rows on screen are bound to their own index, and few row views were made. */
    private static String bound(ShimTable table) {
        ((ShimActivity) Shim.context()).getWindow().removeOnFrameMetricsAvailableListener(listener);
        ListView list = table.list;
        int first = list.getFirstVisiblePosition();
        if (first < 20) {
            return "the fling moved the table to row " + first + " only";
        }
        for (int index = 0; index < list.getChildCount(); index++) {
            ShimTable.RowView view = (ShimTable.RowView) list.getChildAt(index);
            String wanted = "Row " + (first + index);
            if (view.row != first + index || !wanted.equals(view.boundText(0))) {
                return "row " + (first + index) + " shows " + view.boundText(0);
            }
        }
        int limit = list.getChildCount() + 4;
        if (table.rowViewsMade > limit) {
            return table.rowViewsMade + " row views were made for " + list.getChildCount() + " on screen";
        }
        summary = "binds=" + table.binds + " rowViews=" + table.rowViewsMade + " onScreen=" + list.getChildCount() + " first=" + first;
        return null;
    }

    /** The REPORT line, for the program's own output. */
    public static String report() {
        return "frames=" + frames + " janky=" + janky + " worstMs=" + (worstNanos / 1.0e6)
            + " uiMeanMs=" + (frames == 0 ? 0.0 : uiNanos / 1.0e6 / frames) + " uiWorstMs=" + (worstUiNanos / 1.0e6) + " uiOver120=" + uiOver120 + " refreshHz=" + Shim.onUi(CompositeTouches::refreshRate) + " " + summary;
    }
}
