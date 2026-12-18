/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.res.ColorStateList;
import android.content.res.TypedArray;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.text.TextUtils;
import android.util.SparseArray;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.Menu;
import android.view.MenuItem;
import android.view.SubMenu;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.widget.Checkable;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.PopupWindow;
import android.widget.SearchView;
import android.widget.TextView;
import android.widget.Toolbar;
import java.util.ArrayList;
import java.util.concurrent.Callable;

/**
 * The composite views of ../Shim/ShimViews.h on Android, built from the
 * framework's own widgets (docs/design/native-and-themed-ui.md, 8.8): a
 * Toolbar with its action menu, a sliding split of hosts (ShimSplit), a
 * ListView that recycles rows by view type (ShimTable), a PopupWindow, an
 * AlertDialog and a tab strip (ShimTabs). The app links no library beyond
 * the platform, so the AndroidX widgets (MaterialToolbar, SlidingPaneLayout,
 * RecyclerView, TabLayout) are not available; each view here is the
 * framework class those are built on, or the same design over framework
 * views.
 *
 * AndroidViews.c calls the static methods below from the program's thread;
 * each does its work on the UI thread (Shim.onUi). What a person does is
 * pushed as the events ShimViews.h names.
 */
final class ShimViews {
    private ShimViews() {}

    static final int HOST_RESIZED = 53, TOOLBAR_ITEM = 54, TOOLBAR_TOGGLE = 55, TOOLBAR_SEARCH = 56;
    static final int SPLIT_RESIZED = 57, SPLIT_COLLAPSED = 58, SPLIT_ITEM = 59;
    static final int TABLE_VISIBLE = 60, TABLE_SELECTION = 61, TABLE_ACTIVATED = 62, TABLE_SORT = 63, TABLE_EXPANDED = 64, TABLE_EDITED = 65, TABLE_TOGGLED = 66;
    static final int POPOVER_CLOSED = 67, DIALOG_CLOSED = 68;
    static final int TAB_SELECTED = 69, TAB_CLOSE_REQUESTED = 70, TAB_MOVED = 71, TAB_ADD_REQUESTED = 72;
    static final int WINDOW_RESIZED = 6;

    /* Shim.Control kinds, after Shim's own. */
    static final int HOST = 15, TOOLBAR = 16, SPLIT = 17, TABLE = 18, POPOVER = 19, DIALOG = 20, TABS = 21;

    /** What every composite view's state is: it knows its window, and lets go of its views. */
    interface Composite {
        /** The window the view is in now, or null. */
        Shim.Window window();

        /** The view's control is being destroyed. UI thread. */
        void destroy();
    }

    /** Minimum touch target of the Material guidelines, in points. */
    static final double TOUCH_TARGET = 48.0;

    static void push(int type, Shim.Control control, int data1, int data2, double x, double y, int down, String text) {
        int window = Shim.windowIdOf(control);
        Shim.push(type, window, control.id, (float) x, (float) y, 0, 0, 0, 0, 0, 0, 0, data1, data2, down, 0.0, text);
    }

    /** The window a control is in, through the hosts it is placed in. UI thread. */
    static Shim.Window windowOf(Shim.Control control) {
        if (control.window != null) {
            return control.window;
        }
        if (control.composite instanceof Composite) {
            Shim.Window window = ((Composite) control.composite).window();
            if (window != null) {
                return window;
            }
        }
        if (control.container instanceof Host) {
            return ((Host) control.container).window();
        }
        return null;
    }

    static void destroyed(Shim.Control control) {
        if (control.composite instanceof Composite) {
            ((Composite) control.composite).destroy();
        }
    }

    /** The activity's Back: closes an open overlay pane first. UI thread. */
    static boolean back() {
        for (int index = splits.size() - 1; index >= 0; index--) {
            if (splits.valueAt(index).back()) {
                return true;
            }
        }
        return false;
    }

    static void titleChanged(Shim.Window window) {
        Bar bar = bars.get(window.id);
        if (bar != null) {
            bar.toolbar.setTitle(window.title);
        }
    }

    /* ---- Look ---------------------------------------------------------- */

    static int color(int attribute, int otherwise) {
        TypedArray values = Shim.themed().getTheme().obtainStyledAttributes(new int[] {attribute});
        int found = values.getColor(0, otherwise);
        values.recycle();
        return found;
    }

    static ColorStateList colors(int attribute, int otherwise) {
        TypedArray values = Shim.themed().getTheme().obtainStyledAttributes(new int[] {attribute});
        ColorStateList found = values.getColorStateList(0);
        values.recycle();
        return found != null ? found : ColorStateList.valueOf(otherwise);
    }

    static Drawable drawable(int attribute) {
        TypedArray values = Shim.themed().getTheme().obtainStyledAttributes(new int[] {attribute});
        Drawable found = values.getDrawable(0);
        values.recycle();
        return found;
    }

    static int surface() {
        return color(android.R.attr.colorBackground, Shim.dark ? 0xFF1E1E21 : 0xFFF7F7F9);
    }

    static int textColor() {
        return color(android.R.attr.textColorPrimary, Shim.dark ? 0xFFFFFFFF : 0xFF000000);
    }

    static int lineColor() {
        return (textColor() & 0x00FFFFFF) | 0x1F000000;
    }

    /** A symbol tinted as the theme tints icons, or null. */
    static Drawable symbol(String name, double points) {
        ShimSymbol symbol = ShimSymbol.of(name, points);
        if (symbol != null) {
            symbol.setTintList(colors(android.R.attr.colorControlNormal, textColor()));
        }
        return symbol;
    }

    static <T> T onUi(Callable<T> work) {
        return Shim.onUi(work);
    }

    static Shim.Control control(int handle, int kind) {
        Shim.Control control = Shim.controlOf(handle);
        return control != null && control.kind == kind ? control : null;
    }

    /* ---- Hosts --------------------------------------------------------- */

    /**
     * A host: a view in which BTRC places controls absolutely, as in a
     * window. It belongs to a composite view (a split pane, a popover, a
     * dialog or a tab), whose id and pane its HOST_RESIZED events carry.
     * Its background, if any, is cut where holes are placed, so drawn
     * content beneath shows through.
     */
    static final class Host extends FrameLayout implements Composite {
        final Shim.Control control = new Shim.Control();
        final Shim.Control owner;
        final int pane;
        final ArrayList<Slot> placedSlots = new ArrayList<>();
        final ArrayList<Rect> holes = new ArrayList<>();
        private int lastX, lastY, lastWidth = -1, lastHeight;
        private boolean lastExposed;

        Host(Context context, Shim.Control owner, int pane) {
            super(context);
            this.owner = owner;
            this.pane = pane;
            control.kind = HOST;
            control.id = owner.id;
            control.view = this;
            control.composite = this;
            setClipChildren(true);
            Shim.register(control, false);
        }

        @Override
        public Shim.Window window() {
            return windowOf(owner);
        }

        @Override
        public void destroy() {}

        void place(int[] handles, float[] rectangles) {
            /* No window: a control in a host finds its window through the host, which may move (a popover). */
            Shim.place(this, placedSlots, 0, null, handles, rectangles, holes);
            invalidate();
        }

        @Override
        public void draw(Canvas canvas) {
            if (holes.isEmpty() || getBackground() == null) {
                super.draw(canvas);
                return;
            }
            int saved = canvas.save();
            for (Rect hole : holes) {
                canvas.clipOutRect(hole);
            }
            getBackground().draw(canvas);
            canvas.restoreToCount(saved);
            dispatchDraw(canvas);
        }

        @Override
        protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            super.onSizeChanged(width, height, oldWidth, oldHeight);
            if (owner.kind != TABS && owner.kind != SPLIT) {
                push(HOST_RESIZED, owner, pane, 0, Shim.points(width), Shim.points(height), 0, null);
            }
        }

        /* A split or tab knows when a pane moved or was covered, even if
         * Android never calls onSizeChanged. Report only changed frames. */
        void reportFrame(int x, int y, boolean exposed) {
            int width = getWidth();
            int height = getHeight();
            if (x == lastX && y == lastY && width == lastWidth && height == lastHeight && exposed == lastExposed) {
                return;
            }
            lastX = x;
            lastY = y;
            lastWidth = width;
            lastHeight = height;
            lastExposed = exposed;
            Shim.push(HOST_RESIZED, Shim.windowIdOf(owner), owner.id, (float) Shim.points(width), (float) Shim.points(height),
                    (float) Shim.points(x), (float) Shim.points(y), 0, 0, 0, 0, 0, pane, exposed ? 1 : -1, 0, 0.0, null);
        }
    }

    /** The host of `handle`: a host a view made, or a popover, which is one. UI thread. */
    static Host hostOf(int handle) {
        Shim.Control control = Shim.controlOf(handle);
        if (control == null) {
            return null;
        }
        if (control.kind == HOST) {
            return (Host) control.composite;
        }
        return control.kind == POPOVER ? ((Popover) control.composite).host : null;
    }

    static void hostPlace(final int handle, final int[] handles, final float[] rectangles) {
        Shim.onUi(() -> {
            Host host = hostOf(handle);
            if (host != null) {
                host.place(handles, rectangles);
            }
        });
    }

    /** {width, height} in points. */
    static double[] hostSize(final int handle) {
        return onUi(() -> {
            Host host = hostOf(handle);
            if (host == null) {
                return new double[] {0.0, 0.0};
            }
            return new double[] {Shim.points(host.getWidth()), Shim.points(host.getHeight())};
        });
    }

    /* ---- Toolbar ------------------------------------------------------- */

    static final SparseArray<Bar> bars = new SparseArray<>();

    static final int ITEM_BUTTON = 0, ITEM_TOGGLE = 1, ITEM_MENU = 2, ITEM_SEARCH = 3, ITEM_SPACE = 4, ITEM_SEPARATOR = 5;

    /** A toggle in the bar: its symbol (or label) over a filled circle while it is on. */
    static final class ToggleItem extends TextView implements Checkable {
        private boolean checked;
        private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);

        ToggleItem(Context context, String label, Drawable symbol) {
            super(context);
            int target = Shim.pixels(TOUCH_TARGET);
            setMinWidth(target);
            setMinHeight(target);
            setGravity(Gravity.CENTER);
            setBackground(drawable(android.R.attr.selectableItemBackgroundBorderless));
            setContentDescription(label);
            if (symbol != null) {
                symbol.setBounds(0, 0, symbol.getIntrinsicWidth(), symbol.getIntrinsicHeight());
                setCompoundDrawablesRelative(symbol, null, null, null);
                int side = (target - symbol.getIntrinsicWidth()) / 2;
                setPaddingRelative(side, 0, side, 0);
            } else {
                setText(label);
                setAllCaps(false);
                setPaddingRelative(Shim.pixels(12), 0, Shim.pixels(12), 0);
            }
            fill.setColor((color(android.R.attr.colorControlActivated, 0xFF6750A4) & 0x00FFFFFF) | 0x3D000000);
            if (Build.VERSION.SDK_INT >= 26) {
                setTooltipText(label);
            }
        }

        @Override
        public boolean isChecked() {
            return checked;
        }

        @Override
        public void setChecked(boolean wanted) {
            if (checked != wanted) {
                checked = wanted;
                refreshDrawableState();
                invalidate();
            }
        }

        @Override
        public void toggle() {
            setChecked(!checked);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            if (checked) {
                float radius = Math.min(getWidth(), getHeight()) / 2.0f - Shim.pixels(4);
                canvas.drawCircle(getWidth() / 2.0f, getHeight() / 2.0f, radius, fill);
            }
            super.onDraw(canvas);
        }

        @Override
        @SuppressWarnings("deprecation")
        public void onInitializeAccessibilityNodeInfo(android.view.accessibility.AccessibilityNodeInfo info) {
            super.onInitializeAccessibilityNodeInfo(info);
            info.setClassName(android.widget.ToggleButton.class.getName());
            info.setCheckable(true);
            info.setChecked(checked);
        }
    }

    /** A window's toolbar: the framework Toolbar across the top, under the status bar's inset. */
    static final class Bar implements Composite {
        final Shim.Control control;
        final Shim.Window window;
        final LinearLayout strip;
        Toolbar toolbar;
        final SparseArray<MenuItem> items = new SparseArray<>();
        final SparseArray<Integer> kinds = new SparseArray<>();
        final SparseArray<ToggleItem> toggles = new SparseArray<>();
        private boolean restoringQuery;
        int group;
        int order;
        int height;

        /* The insets before Android 11 come from the calls it deprecated. */
        @SuppressWarnings("deprecation")
        Bar(Shim.Control control, Shim.Window window) {
            this.control = control;
            this.window = window;
            strip = new LinearLayout(Shim.themed());
            strip.setGravity(Gravity.CENTER_VERTICAL);
            strip.setBackgroundColor(surface());
            toolbar = addToolbar();
            strip.setOnApplyWindowInsetsListener((view, insets) -> {
                int top;
                int left;
                int right;
                if (Build.VERSION.SDK_INT >= 30) {
                    android.graphics.Insets bars = insets.getInsets(WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                    top = bars.top;
                    left = bars.left;
                    right = bars.right;
                } else {
                    top = insets.getSystemWindowInsetTop();
                    left = insets.getSystemWindowInsetLeft();
                    right = insets.getSystemWindowInsetRight();
                }
                view.setPadding(left, top, right, 0);
                return insets;
            });
            strip.addOnLayoutChangeListener((view, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom) -> {
                if (bottom - top != height) {
                    height = bottom - top;
                    ShimSplit split = splits.get(window.id);
                    if (split != null) {
                        split.setTopInset(height);
                    }
                    /* The content's top moved: BTRC lays it out again. */
                    Shim.push(WINDOW_RESIZED, window.id, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0.0, null);
                }
            });
            control.view = new View(Shim.activity());
            control.composite = this;
            FrameLayout.LayoutParams where = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.TOP);
            window.addView(strip, where);
            strip.requestApplyInsets();
        }

        private Toolbar addToolbar() {
            Toolbar bar = new Toolbar(strip.getContext());
            bar.setTitle(window.title);
            bar.getMenu().setGroupDividerEnabled(true);
            bar.setOnMenuItemClickListener(this::clicked);
            strip.addView(bar, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.0f));
            return bar;
        }

        @Override
        public Shim.Window window() {
            return window;
        }

        @Override
        public void destroy() {
            window.removeView(strip);
            if (bars.get(window.id) == this) {
                bars.remove(window.id);
                ShimSplit split = splits.get(window.id);
                if (split != null) {
                    split.setTopInset(0);
                }
            }
        }

        private boolean clicked(MenuItem item) {
            Integer kind = kinds.get(item.getItemId());
            if (kind == null) {
                return false;
            }
            switch (kind) {
                case ITEM_BUTTON:
                    push(TOOLBAR_ITEM, control, item.getItemId(), 0, 0, 0, 0, null);
                    return true;
                case ITEM_TOGGLE:
                    /* From the overflow menu, where the toggle is a checkable item. */
                    toggled(item.getItemId(), !item.isChecked());
                    return true;
                default:
                    return false;
            }
        }

        private void toggled(int item, boolean checked) {
            MenuItem menuItem = items.get(item);
            if (menuItem != null) {
                menuItem.setChecked(checked);
            }
            ToggleItem view = toggles.get(item);
            if (view != null) {
                view.setChecked(checked);
            }
            push(TOOLBAR_TOGGLE, control, item, checked ? 1 : 0, 0, 0, 0, null);
        }

        void add(int kind, final int item, String label, String symbolName, String extra, boolean flag, int menuToken, int[] menuFields, String[] menuLabels) {
            Menu menu = toolbar.getMenu();
            switch (kind) {
                case ITEM_SPACE:
                    /* A Toolbar aligns its actions to the end. Let the leading
                     * group wrap its actions and put the title and remaining
                     * actions in the space left over. Both keep native menus. */
                    if (flag && menu.size() != 0 && strip.getChildCount() == 1) {
                        toolbar.setTitle(null);
                        toolbar.setContentInsetsRelative(0, 0);
                        toolbar.setLayoutParams(new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
                        toolbar = addToolbar();
                    }
                    return;
                case ITEM_SEPARATOR:
                    group++;
                    return;
                default:
                    break;
            }
            Drawable symbol = symbol(symbolName, 24.0);
            MenuItem added;
            if (kind == ITEM_MENU) {
                SubMenu submenu = menu.addSubMenu(group, item, order++, label);
                submenu.setGroupDividerEnabled(true);
                if (menuFields != null) {
                    new ShimMenus(menuToken, menuFields, menuLabels).populateFrom(submenu);
                }
                added = submenu.getItem();
            } else {
                added = menu.add(group, item, order++, label);
            }
            items.put(item, added);
            kinds.put(item, kind);
            if (symbol != null) {
                added.setIcon(symbol);
            }
            added.setContentDescription(label);
            int show = symbol != null ? MenuItem.SHOW_AS_ACTION_IF_ROOM : MenuItem.SHOW_AS_ACTION_IF_ROOM | MenuItem.SHOW_AS_ACTION_WITH_TEXT;
            switch (kind) {
                case ITEM_BUTTON:
                    if (extra != null && !extra.isEmpty()) {
                        added.setTooltipText(extra);
                    }
                    break;
                case ITEM_TOGGLE: {
                    added.setCheckable(true).setChecked(flag);
                    ToggleItem view = new ToggleItem(toolbar.getContext(), label, symbol == null ? null : symbol(symbolName, 24.0));
                    view.setChecked(flag);
                    view.setOnClickListener(clicked -> toggled(item, !view.isChecked()));
                    toggles.put(item, view);
                    added.setActionView(view);
                    break;
                }
                case ITEM_SEARCH: {
                    if (symbol == null) {
                        added.setIcon(symbol("search", 24.0));
                    }
                    SearchView search = new SearchView(toolbar.getContext());
                    search.setQueryHint(extra);
                    search.setOnQueryTextListener(new SearchView.OnQueryTextListener() {
                        @Override
                        public boolean onQueryTextSubmit(String query) {
                            push(TOOLBAR_SEARCH, control, item, 0, 0, 0, 0, query);
                            search.clearFocus();
                            return true;
                        }

                        @Override
                        public boolean onQueryTextChange(String text) {
                            if (!restoringQuery) {
                                push(TOOLBAR_SEARCH, control, item, 0, 0, 0, 0, text);
                            }
                            return true;
                        }
                    });
                    added.setActionView(search);
                    show |= MenuItem.SHOW_AS_ACTION_COLLAPSE_ACTION_VIEW;
                    break;
                }
                default:
                    break;
            }
            added.setShowAsAction(show);
        }

        void set(int item, int what, boolean flag, String label) {
            MenuItem menuItem = items.get(item);
            if (menuItem == null) {
                return;
            }
            ToggleItem toggle = toggles.get(item);
            switch (what) {
                case 0:
                    menuItem.setEnabled(flag);
                    if (toggle != null) {
                        toggle.setEnabled(flag);
                        toggle.setAlpha(flag ? 1.0f : 0.38f);
                    }
                    break;
                case 1:
                    menuItem.setChecked(flag);
                    if (toggle != null) {
                        toggle.setChecked(flag);
                    }
                    break;
                case 3:
                case 4:
                    if (!(menuItem.getActionView() instanceof SearchView)) {
                        return;
                    }
                    SearchView field = (SearchView) menuItem.getActionView();
                    boolean focus = what == 4;
                    if (focus && !menuItem.isEnabled()) {
                        return;
                    }
                    // Expanding a SearchView clears its query. Restore it before
                    // accepting user edits and leave a live selection alone.
                    String query = focus ? field.getQuery().toString() : label;
                    restoringQuery = true;
                    try {
                        if (focus && !menuItem.isActionViewExpanded()) {
                            menuItem.expandActionView();
                        }
                        if (!TextUtils.equals(field.getQuery(), query)) {
                            field.setQuery(query, false);
                        }
                    } finally {
                        restoringQuery = false;
                    }
                    if (focus) {
                        field.requestFocus();
                    }
                    break;
                default:
                    if (menuItem.getActionView() instanceof SearchView) {
                        ((SearchView) menuItem.getActionView()).setQueryHint(label);
                    }
                    if (!TextUtils.equals(menuItem.getTitle(), label)) {
                        menuItem.setTitle(label);
                        menuItem.setContentDescription(label);
                        if (toggle != null) {
                            toggle.setContentDescription(label);
                            if (toggle.getCompoundDrawablesRelative()[0] == null) {
                                toggle.setText(label);
                            }
                        }
                    }
                    break;
            }
        }

        /** The points from the window's top to the bar's bottom. */
        double inset() {
            int measured = strip.getHeight();
            if (measured == 0) {
                int width = window.getWidth() > 0 ? window.getWidth() : Shim.activity().frame().getWidth();
                strip.measure(View.MeasureSpec.makeMeasureSpec(Math.max(width, 1), View.MeasureSpec.EXACTLY), View.MeasureSpec.makeMeasureSpec(0, View.MeasureSpec.UNSPECIFIED));
                measured = strip.getMeasuredHeight();
            }
            return Shim.points(measured);
        }
    }

    static int toolbarCreate(final int windowId, final int id) {
        return onUi(() -> {
            Shim.Window window = Shim.windowOf(windowId);
            if (window == null || bars.get(windowId) != null) {
                return 0;
            }
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = TOOLBAR;
            Bar bar = new Bar(control, window);
            bars.put(windowId, bar);
            return Shim.register(control);
        });
    }

    static void toolbarAdd(final int handle, final int kind, final int item, final String label, final String symbol, final String extra, final boolean flag, final int menuToken, final int[] menuFields, final String[] menuLabels) {
        Shim.onUi(() -> {
            Shim.Control control = control(handle, TOOLBAR);
            if (control != null) {
                ((Bar) control.composite).add(kind, item, label, symbol, extra, flag, menuToken, menuFields, menuLabels);
            }
        });
    }

    static void toolbarSet(final int handle, final int item, final int what, final boolean flag, final String label) {
        Shim.onUi(() -> {
            Shim.Control control = control(handle, TOOLBAR);
            if (control != null) {
                ((Bar) control.composite).set(item, what, flag, label);
            }
        });
    }

    static double toolbarInset(final int handle) {
        return onUi(() -> {
            Shim.Control control = control(handle, TOOLBAR);
            return control == null ? 0.0 : ((Bar) control.composite).inset();
        });
    }

    /* ---- Split --------------------------------------------------------- */

    static final SparseArray<ShimSplit> splits = new SparseArray<>();

    static int splitCreate(final int windowId, final int id, final int panes) {
        return onUi(() -> {
            Shim.Window window = Shim.windowOf(windowId);
            if (window == null || splits.get(windowId) != null || panes < 2 || panes > 3) {
                return 0;
            }
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = SPLIT;
            control.view = new View(Shim.activity());
            ShimSplit split = new ShimSplit(control, window, panes);
            control.composite = split;
            splits.put(windowId, split);
            window.addView(split, 1, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            window.below++;
            Bar bar = bars.get(windowId);
            split.setTopInset(bar == null ? 0 : bar.height);
            return Shim.register(control);
        });
    }

    static ShimSplit split(int handle) {
        Shim.Control control = control(handle, SPLIT);
        return control == null ? null : (ShimSplit) control.composite;
    }

    static int splitPane(final int handle, final int pane) {
        return onUi(() -> {
            ShimSplit split = split(handle);
            return split == null || pane < 0 || pane >= split.hosts.length ? 0 : split.hosts[pane].control.handle;
        });
    }

    static void splitSetWidths(final int handle, final int pane, final double minimum, final double preferred, final double maximum) {
        Shim.onUi(() -> {
            ShimSplit split = split(handle);
            if (split != null) {
                split.setWidths(pane, minimum, preferred, maximum);
            }
        });
    }

    static void splitSetCollapsed(final int handle, final int pane, final boolean collapsed) {
        Shim.onUi(() -> {
            ShimSplit split = split(handle);
            if (split != null) {
                split.setCollapsed(pane, collapsed, false);
            }
        });
    }

    static boolean splitCollapsed(final int handle, final int pane) {
        return onUi(() -> {
            ShimSplit split = split(handle);
            return split != null && split.collapsed(pane);
        });
    }

    static double splitWidth(final int handle, final int pane) {
        return onUi(() -> {
            ShimSplit split = split(handle);
            return split == null ? 0.0 : split.width(pane);
        });
    }

    static void splitAddItem(final int handle, final int item, final int parent, final String label, final String symbol) {
        Shim.onUi(() -> {
            ShimSplit split = split(handle);
            if (split != null) {
                split.addItem(item, parent, label, symbol);
            }
        });
    }

    static void splitSelectItem(final int handle, final int item) {
        Shim.onUi(() -> {
            ShimSplit split = split(handle);
            if (split != null) {
                split.selectItem(item);
            }
        });
    }

    /* ---- Table --------------------------------------------------------- */

    static int tableCreate(final int id, final boolean outline) {
        return onUi(() -> {
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = TABLE;
            ShimTable table = new ShimTable(Shim.themed(), control, outline);
            control.view = table;
            control.composite = table;
            return Shim.register(control);
        });
    }

    static ShimTable table(int handle) {
        Shim.Control control = control(handle, TABLE);
        return control == null ? null : (ShimTable) control.composite;
    }

    static void tableAddColumn(final int handle, final int column, final String title, final double width, final int flags) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.addColumn(column, title, width, flags);
            }
        });
    }

    /* The table setters share one shape, (handle, int, int, boolean), so AndroidViews.c calls them all through one helper. */
    static void tableSetRowCount(final int handle, final int rows, int unused, boolean unusedFlag) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.setRowCount(rows);
            }
        });
    }

    /**
     * The cells and outlines BTRC set since the last call, at once. `cells`
     * holds (row, column) per cell; `text` the UTF-8 of each cell's text and
     * then its symbol, ending at `ends`; `outlines` (row, depth, expandable,
     * expanded) per row.
     */
    static void tableUpdate(final int handle, final int[] cells, final byte[] text, final int[] ends, final boolean[] checked, final int[] outlines) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.update(cells, text, ends, checked, outlines);
            }
        });
    }

    static void tableReloadRows(final int handle, final int first, final int count, boolean unusedFlag) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.reloadRows(first, count);
            }
        });
    }

    static void tableSetSelection(final int handle, final int first, final int count, final boolean extend) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.setSelection(first, count, extend);
            }
        });
    }

    static int tableSelectedCount(final int handle) {
        return onUi(() -> {
            ShimTable table = table(handle);
            return table == null ? 0 : table.selectedCount();
        });
    }

    static int tableSelected(final int handle, final int index) {
        return onUi(() -> {
            ShimTable table = table(handle);
            return table == null ? -1 : table.selected(index);
        });
    }

    static void tableScrollToRow(final int handle, final int row, int unused, boolean unusedFlag) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.scrollToRow(row);
            }
        });
    }

    static void tableSetSort(final int handle, final int column, int unused, final boolean ascending) {
        Shim.onUi(() -> {
            ShimTable table = table(handle);
            if (table != null) {
                table.setSort(column, ascending);
            }
        });
    }

    /* ---- Popover ------------------------------------------------------- */

    /** A popover: a host in a PopupWindow, placed beside its anchor on the preferred edge, or the opposite one when that does not fit. */
    static final class Popover implements Composite {
        final Shim.Control control;
        final Host host;
        final FrameLayout frame;
        final PopupWindow popup;
        Shim.Window window;
        int width;
        int height;
        boolean closing;

        Popover(Shim.Control control) {
            this.control = control;
            Context context = Shim.themed();
            host = new Host(context, control, 0);
            frame = new FrameLayout(context) {
                @Override
                protected void onAttachedToWindow() {
                    super.onAttachedToWindow();
                    if (!hasFocus()) {
                        requestFocus();
                    }
                }

                @Override
                public void onWindowFocusChanged(boolean hasWindowFocus) {
                    super.onWindowFocusChanged(hasWindowFocus);
                    if (hasWindowFocus && !hasFocus()) {
                        requestFocus();
                    }
                }

                @Override
                public boolean dispatchKeyEvent(KeyEvent event) {
                    if (event.getKeyCode() != KeyEvent.KEYCODE_ESCAPE) {
                        return super.dispatchKeyEvent(event);
                    }
                    if (event.getAction() == KeyEvent.ACTION_UP && !event.isCanceled()) {
                        popup.dismiss();
                    }
                    return true;
                }
            };
            frame.setFocusable(true);
            frame.setFocusableInTouchMode(true);
            frame.setFocusedByDefault(true);
            frame.addView(host, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            GradientDrawable background = new GradientDrawable();
            background.setColor(color(android.R.attr.colorBackgroundFloating, surface()));
            background.setCornerRadius(Shim.pixels(16));
            frame.setBackground(background);
            frame.setClipToOutline(true);
            width = Shim.pixels(320);
            height = Shim.pixels(240);
            popup = new PopupWindow(frame, width, height, true);
            popup.setBackgroundDrawable(new ColorDrawable(0));
            popup.setElevation(Shim.pixels(8));
            popup.setOutsideTouchable(true);
            /* Closed by the program, it says nothing, as on the other toolkits; dismissed by the person, it says so. */
            popup.setOnDismissListener(() -> {
                if (closing) {
                    closing = false;
                    return;
                }
                push(POPOVER_CLOSED, control, 1, 0, 0, 0, 0, null);
            });
        }

        @Override
        public Shim.Window window() {
            return window;
        }

        @Override
        public void destroy() {
            if (popup.isShowing()) {
                popup.setOnDismissListener(null);
                popup.dismiss();
            }
            Shim.forget(host.control.handle);
        }

        void setSize(double widthPoints, double heightPoints) {
            width = Shim.pixels(widthPoints);
            height = Shim.pixels(heightPoints);
            if (popup.isShowing()) {
                popup.update(width, height);
            } else {
                popup.setWidth(width);
                popup.setHeight(height);
            }
        }

        /* Where the popover goes, in the window's pixels: beside `anchor` on `edge`, flipped when it does not fit and kept inside. */
        int[] position(Rect anchor, Rect bounds, int edge) {
            int gap = Shim.pixels(4);
            int margin = Shim.pixels(8);
            boolean rtl = host.getLayoutDirection() == View.LAYOUT_DIRECTION_RTL;
            int x;
            int y;
            if (edge == 0 || edge == 1) {
                boolean below = edge == 0;
                if (below && anchor.bottom + gap + height > bounds.bottom && anchor.top - gap - height >= bounds.top) {
                    below = false;
                } else if (!below && anchor.top - gap - height < bounds.top && anchor.bottom + gap + height <= bounds.bottom) {
                    below = true;
                }
                y = below ? anchor.bottom + gap : anchor.top - gap - height;
                x = anchor.centerX() - width / 2;
            } else {
                boolean left = (edge == 2) != rtl;
                if (left && anchor.left - gap - width < bounds.left && anchor.right + gap + width <= bounds.right) {
                    left = false;
                } else if (!left && anchor.right + gap + width > bounds.right && anchor.left - gap - width >= bounds.left) {
                    left = true;
                }
                x = left ? anchor.left - gap - width : anchor.right + gap;
                y = anchor.centerY() - height / 2;
            }
            x = Math.max(bounds.left + margin, Math.min(x, bounds.right - margin - width));
            y = Math.max(bounds.top + margin, Math.min(y, bounds.bottom - margin - height));
            return new int[] {x, y};
        }

        boolean show(Shim.Control anchor, Shim.Window shownIn, double x, double y, double w, double h, int edge) {
            Shim.Window target = shownIn;
            Rect where;
            if (anchor != null) {
                View view = anchor.view;
                if (view == null || !view.isAttachedToWindow()) {
                    return false;
                }
                int[] origin = new int[2];
                view.getLocationInWindow(origin);
                where = new Rect(origin[0], origin[1], origin[0] + view.getWidth(), origin[1] + view.getHeight());
                if (target == null) {
                    target = windowOf(anchor);
                }
            } else {
                if (target == null || !target.isAttachedToWindow()) {
                    return false;
                }
                int[] origin = new int[2];
                target.getLocationInWindow(origin);
                where = new Rect(origin[0] + Shim.pixels(x), origin[1] + Shim.pixels(y), origin[0] + Shim.pixels(x + w), origin[1] + Shim.pixels(y + h));
            }
            if (target == null || !target.isShown()) {
                return false;
            }
            window = target;
            int[] origin = new int[2];
            target.getLocationInWindow(origin);
            Rect bounds = new Rect(origin[0], origin[1], origin[0] + target.getWidth(), origin[1] + target.getHeight());
            int[] at = position(where, bounds, edge);
            if (popup.isShowing()) {
                popup.update(at[0], at[1], width, height);
            } else {
                popup.showAtLocation(target, Gravity.NO_GRAVITY, at[0], at[1]);
            }
            if (!frame.hasFocus()) {
                frame.requestFocus();
            }
            return true;
        }

        void close() {
            if (popup.isShowing()) {
                closing = true;
                popup.dismiss();
            }
        }
    }

    static int popoverCreate(final int id) {
        return onUi(() -> {
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = POPOVER;
            control.view = new View(Shim.activity());
            control.composite = new Popover(control);
            return Shim.register(control);
        });
    }

    static Popover popover(int handle) {
        Shim.Control control = control(handle, POPOVER);
        return control == null ? null : (Popover) control.composite;
    }

    static void popoverSetSize(final int handle, final double width, final double height) {
        Shim.onUi(() -> {
            Popover popover = popover(handle);
            if (popover != null) {
                popover.setSize(width, height);
            }
        });
    }

    static boolean popoverShow(final int handle, final int anchor, final int windowId, final double x, final double y, final double width, final double height, final int edge) {
        return onUi(() -> {
            Popover popover = popover(handle);
            if (popover == null) {
                return false;
            }
            Shim.Control anchorControl = anchor == 0 ? null : Shim.controlOf(anchor);
            return popover.show(anchorControl, Shim.windowOf(windowId), x, y, width, height, edge);
        });
    }

    static void popoverClose(final int handle) {
        Shim.onUi(() -> {
            Popover popover = popover(handle);
            if (popover != null) {
                popover.close();
            }
        });
    }

    /* ---- Dialog -------------------------------------------------------- */

    /** A content dialog: an AlertDialog whose custom view is a host, with up to three buttons. */
    static final class ContentDialog implements Composite {
        static final int CLOSE = 0, PRIMARY = 1, SECONDARY = 2;
        final Shim.Control control;
        final Shim.Window window;
        final Host host;
        final AlertDialog dialog;
        final String[] labels = new String[3];
        int defaultButton = -1;
        boolean closing;
        boolean reported;

        ContentDialog(Shim.Control control, Shim.Window window, String title) {
            this.control = control;
            this.window = window;
            int theme = Shim.dark ? android.R.style.Theme_DeviceDefault_Dialog_Alert : android.R.style.Theme_DeviceDefault_Light_Dialog_Alert;
            dialog = new AlertDialog.Builder(Shim.activity(), theme).create();
            dialog.setTitle(title);
            host = new Host(dialog.getContext(), control, 0);
            FrameLayout frame = new FrameLayout(dialog.getContext());
            frame.addView(host, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, Shim.pixels(200)));
            dialog.setView(frame);
            dialog.setCanceledOnTouchOutside(true);
            dialog.setOnKeyListener((shown, code, event) -> {
                if (code == KeyEvent.KEYCODE_ESCAPE) {
                    if (event.getAction() == KeyEvent.ACTION_UP && !event.isCanceled()) {
                        shown.cancel();
                    }
                    return true;
                }
                if ((code != KeyEvent.KEYCODE_ENTER && code != KeyEvent.KEYCODE_NUMPAD_ENTER) || !event.hasNoModifiers()) {
                    return false;
                }
                View focused = dialog.getCurrentFocus();
                if (focused instanceof android.widget.Button || (focused instanceof android.widget.EditText
                        && (((android.widget.EditText) focused).getInputType() & android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE) != 0)) {
                    return false;
                }
                if (defaultButton < 0 || defaultButton >= labels.length || labels[defaultButton] == null) {
                    return false;
                }
                if (event.getAction() == KeyEvent.ACTION_UP && !event.isCanceled()) {
                    dialog.getButton(which(defaultButton)).performClick();
                }
                return true;
            });
            dialog.setOnCancelListener(cancelled -> finish(CLOSE));
            dialog.setOnDismissListener(dismissed -> {
                if (!closing) {
                    finish(CLOSE);
                }
                closing = false;
            });
        }

        @Override
        public Shim.Window window() {
            return window;
        }

        @Override
        public void destroy() {
            closing = true;
            reported = true;
            dialog.dismiss();
            Shim.forget(host.control.handle);
        }

        private void finish(int button) {
            if (!reported) {
                reported = true;
                push(DIALOG_CLOSED, control, button, 0, 0, 0, 0, null);
            }
        }

        private static int which(int button) {
            return button == PRIMARY ? DialogInterface.BUTTON_POSITIVE : button == SECONDARY ? DialogInterface.BUTTON_NEUTRAL : DialogInterface.BUTTON_NEGATIVE;
        }

        void setButtons(String primary, String secondary, String close, int preferred) {
            labels[PRIMARY] = primary;
            labels[SECONDARY] = secondary;
            labels[CLOSE] = close;
            defaultButton = preferred;
            for (int button = 0; button < 3; button++) {
                final int chosen = button;
                if (dialog.isShowing()) {
                    android.widget.Button shown = dialog.getButton(which(button));
                    if (shown != null) {
                        shown.setText(labels[button] == null ? "" : labels[button]);
                        shown.setVisibility(labels[button] == null ? View.GONE : View.VISIBLE);
                    }
                } else if (labels[button] != null) {
                    dialog.setButton(which(button), labels[button], (shown, clicked) -> finish(chosen));
                }
            }
        }

        boolean show() {
            if (!window.isAttachedToWindow()) {
                return false;
            }
            reported = false;
            closing = false;
            dialog.show();
            for (int button = 0; button < 3; button++) {
                android.widget.Button shown = dialog.getButton(which(button));
                if (shown != null) {
                    shown.setVisibility(labels[button] == null ? View.GONE : View.VISIBLE);
                    shown.setMinHeight(Shim.pixels(TOUCH_TARGET));
                }
            }
            if (defaultButton >= 0 && defaultButton < 3) {
                android.widget.Button preferred = dialog.getButton(which(defaultButton));
                if (preferred != null) {
                    preferred.setFocusableInTouchMode(false);
                    preferred.requestFocus();
                }
            }
            return true;
        }

        void close() {
            if (dialog.isShowing()) {
                closing = true;
                reported = true;
                dialog.dismiss();
            }
        }
    }

    static int dialogCreate(final int windowId, final int id, final String title) {
        return onUi(() -> {
            Shim.Window window = Shim.windowOf(windowId);
            if (window == null) {
                return 0;
            }
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = DIALOG;
            control.view = new View(Shim.activity());
            control.composite = new ContentDialog(control, window, title);
            return Shim.register(control);
        });
    }

    static ContentDialog dialog(int handle) {
        Shim.Control control = control(handle, DIALOG);
        return control == null ? null : (ContentDialog) control.composite;
    }

    static int dialogHost(final int handle) {
        return onUi(() -> {
            ContentDialog dialog = dialog(handle);
            return dialog == null ? 0 : dialog.host.control.handle;
        });
    }

    static void dialogSetButtons(final int handle, final String primary, final String secondary, final String close, final int defaultButton) {
        Shim.onUi(() -> {
            ContentDialog dialog = dialog(handle);
            if (dialog != null) {
                dialog.setButtons(primary, secondary, close, defaultButton);
            }
        });
    }

    static boolean dialogShow(final int handle) {
        return onUi(() -> {
            ContentDialog dialog = dialog(handle);
            return dialog != null && dialog.show();
        });
    }

    static void dialogClose(final int handle) {
        Shim.onUi(() -> {
            ContentDialog dialog = dialog(handle);
            if (dialog != null) {
                dialog.close();
            }
        });
    }

    /* ---- Tabs ---------------------------------------------------------- */

    static int tabsCreate(final int id, final int style) {
        return onUi(() -> {
            Shim.Control control = new Shim.Control();
            control.id = id;
            control.kind = TABS;
            ShimTabs tabs = new ShimTabs(Shim.themed(), control, style);
            control.view = tabs;
            control.composite = tabs;
            return Shim.register(control);
        });
    }

    static ShimTabs tabs(int handle) {
        Shim.Control control = control(handle, TABS);
        return control == null ? null : (ShimTabs) control.composite;
    }

    static int tabsInsert(final int handle, final int index, final int tab, final String label, final String symbol, final boolean closable) {
        return onUi(() -> {
            ShimTabs tabs = tabs(handle);
            return tabs == null ? 0 : tabs.insert(index, tab, label, symbol, closable);
        });
    }

    static void tabsRemove(final int handle, final int tab) {
        Shim.onUi(() -> {
            ShimTabs tabs = tabs(handle);
            if (tabs != null) {
                tabs.remove(tab);
            }
        });
    }

    static void tabsSelect(final int handle, final int tab) {
        Shim.onUi(() -> {
            ShimTabs tabs = tabs(handle);
            if (tabs != null) {
                tabs.select(tab, false);
            }
        });
    }

    static void tabsSetLabel(final int handle, final int tab, final String label) {
        Shim.onUi(() -> {
            ShimTabs tabs = tabs(handle);
            if (tabs != null) {
                tabs.setLabel(tab, label);
            }
        });
    }

    static void tabsSetAddButton(final int handle, final boolean shown) {
        Shim.onUi(() -> {
            ShimTabs tabs = tabs(handle);
            if (tabs != null) {
                tabs.setAddButton(shown);
            }
        });
    }

    /* ---- Backdrop ------------------------------------------------------ */

    static final int BACKDROP_NONE = 0, BACKDROP_BASE = 1, BACKDROP_ALTERNATE = 2, BACKDROP_TRANSIENT = 3;
    private static volatile String backdropLimitation = "";

    /**
     * A window's backdrop. Android has no window material like Mica: the
     * base backdrops are the system's own dynamic neutral colours (Android
     * 12 and later, drawn from the wallpaper), and the transient one blurs
     * what is behind the window where the system blurs across windows.
     */
    static boolean windowSetBackdrop(final int windowId, final int kind) {
        return onUi(() -> {
            Shim.Window window = Shim.windowOf(windowId);
            if (window == null) {
                backdropLimitation = "no such window";
                return false;
            }
            backdropLimitation = "";
            switch (kind) {
                case BACKDROP_NONE:
                    window.setBackground(null);
                    window.backdropBlur = false;
                    Shim.showMaterials(window, window.materialsPlaced);
                    return true;
                case BACKDROP_BASE:
                case BACKDROP_ALTERNATE: {
                    if (Build.VERSION.SDK_INT < 31) {
                        backdropLimitation = "the system's dynamic colours need Android 12 (API 31)";
                        return false;
                    }
                    int colour;
                    if (kind == BACKDROP_BASE) {
                        colour = Shim.activity().getColor(Shim.dark ? android.R.color.system_neutral1_900 : android.R.color.system_neutral1_10);
                    } else {
                        colour = Shim.activity().getColor(Shim.dark ? android.R.color.system_neutral2_800 : android.R.color.system_neutral2_50);
                    }
                    window.setBackgroundColor(colour);
                    window.backdropBlur = false;
                    Shim.showMaterials(window, window.materialsPlaced);
                    return true;
                }
                case BACKDROP_TRANSIENT: {
                    String why = Shim.materialLimitation(Shim.activity());
                    if (why != null) {
                        backdropLimitation = why;
                        return false;
                    }
                    window.setBackground(null);
                    window.backdropBlur = true;
                    Shim.showMaterials(window, window.materialsPlaced);
                    return true;
                }
                default:
                    backdropLimitation = "no such backdrop";
                    return false;
            }
        });
    }

    static String backdropLimitation() {
        return backdropLimitation;
    }
}
