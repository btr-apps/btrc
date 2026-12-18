/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.animation.ValueAnimator;
import android.content.Context;
import android.content.res.ColorStateList;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.InsetDrawable;
import android.graphics.drawable.RippleDrawable;
import android.graphics.drawable.StateListDrawable;
import android.util.SparseArray;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.VelocityTracker;
import android.view.View;
import android.view.ViewConfiguration;
import android.view.ViewGroup;
import android.view.animation.PathInterpolator;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.FrameLayout;
import android.widget.ListView;
import android.widget.TextView;
import java.util.ArrayList;

/**
 * A split view: a sidebar, the content and, with three panes, an inspector,
 * each a host. It behaves as the AndroidX SlidingPaneLayout does, built on
 * framework views: when the panes' minimum widths fit, they sit side by
 * side and a drag handle between two of them resizes the outer one;
 * otherwise the content fills the view and the sidebar and inspector slide
 * over it from their edges, over a scrim, opened by a swipe from the edge
 * and closed by a swipe back, a tap on the scrim or Back. The sidebar can
 * be a navigation list instead of a host.
 */
final class ShimSplit extends ViewGroup implements ShimViews.Composite {
    static final int SIDEBAR = 0, CONTENT = 1, INSPECTOR = 2;
    private static final PathInterpolator EMPHASIZED = new PathInterpolator(0.2f, 0.0f, 0.0f, 1.0f);

    final Shim.Control control;
    final Shim.Window window;
    final int count;
    final ShimViews.Host[] hosts;
    private final FrameLayout[] panes;
    private final Handle[] handles = new Handle[3];
    private final View scrim;
    /* Minimum, preferred and maximum widths per pane, in points. */
    private final double[] minimum = {200.0, 320.0, 240.0};
    private final double[] preferred = {280.0, 0.0, 300.0};
    private final double[] maximum = {400.0, 1.0e9, 420.0};
    private final boolean[] collapsed = new boolean[3];
    /* A narrow pass can precede the caller's width setters. Restore only
     * panes folded by layout, never ones the user or program collapsed. */
    private final boolean[] folded = new boolean[3];
    /* How far out a side pane is, 0 hidden to 1 shown, while it is an overlay. */
    private final float[] shown = {1.0f, 1.0f, 1.0f};
    private final ValueAnimator[] animators = new ValueAnimator[3];
    /* Side panes' widths in pixels, as the person or the program set them; 0 until set. */
    private final int[] chosen = new int[3];
    /* Pane widths as last laid out and as last reported. */
    private final int[] laid = new int[3];
    private final int[] reported = {-1, -1, -1};
    private boolean overlay;
    private boolean decided;
    private boolean quietLayout;
    private int top;
    private ListView navigation;
    private Navigation adapter;
    /* An edge swipe or a swipe back in progress: the pane, where it began, and the pane's progress then. */
    private int dragging = -1;
    private float dragStart;
    private float dragFrom;
    private VelocityTracker velocity;

    ShimSplit(Shim.Control control, Shim.Window window, int count) {
        super(Shim.themed());
        this.control = control;
        this.window = window;
        this.count = count;
        Context context = getContext();
        hosts = new ShimViews.Host[count];
        panes = new FrameLayout[count];
        scrim = new View(context);
        scrim.setBackgroundColor(0x52000000);
        scrim.setAlpha(0.0f);
        scrim.setVisibility(View.GONE);
        scrim.setOnClickListener(tapped -> closeOverlays());
        scrim.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        for (int pane = 0; pane < count; pane++) {
            hosts[pane] = new ShimViews.Host(context, control, pane);
            panes[pane] = new FrameLayout(context);
            panes[pane].addView(hosts[pane], new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
            if (pane != CONTENT) {
                panes[pane].setBackgroundColor(ShimViews.surface());
            }
        }
        addView(panes[CONTENT]);
        addView(scrim);
        for (int pane = 0; pane < count; pane++) {
            if (pane != CONTENT) {
                addView(panes[pane]);
                handles[pane] = new Handle(context, pane);
                addView(handles[pane]);
            }
        }
    }

    @Override
    public Shim.Window window() {
        return window;
    }

    @Override
    public void destroy() {
        window.removeView(this);
        window.below--;
        if (ShimViews.splits.get(window.id) == this) {
            ShimViews.splits.remove(window.id);
        }
        for (ShimViews.Host host : hosts) {
            Shim.forget(host.control.handle);
        }
    }

    void setTopInset(int pixels) {
        if (top != pixels) {
            top = pixels;
            requestLayout();
        }
    }

    private boolean side(int pane) {
        return pane != CONTENT && pane >= 0 && pane < count;
    }

    void setWidths(int pane, double min, double pref, double max) {
        if (pane < 0 || pane >= count) {
            return;
        }
        minimum[pane] = Math.max(0.0, min);
        preferred[pane] = pref;
        maximum[pane] = max <= 0.0 ? 1.0e9 : Math.max(max, minimum[pane]);
        if (side(pane)) {
            chosen[pane] = 0;
        }
        quietLayout = true;
        requestLayout();
    }

    boolean collapsed(int pane) {
        return side(pane) && collapsed[pane];
    }

    double width(int pane) {
        if (pane < 0 || pane >= count || (side(pane) && collapsed[pane])) {
            return 0.0;
        }
        return Shim.points(laid[pane]);
    }

    /** Collapses or expands a side pane; `person` says whether a person did, which is reported. */
    void setCollapsed(int pane, boolean wanted, boolean person) {
        if (!side(pane)) {
            return;
        }
        folded[pane] = false;
        if (collapsed[pane] == wanted) {
            return;
        }
        collapsed[pane] = wanted;
        quietLayout = !person;
        if (overlay) {
            animate(pane, wanted ? 0.0f : 1.0f);
        } else {
            shown[pane] = wanted ? 0.0f : 1.0f;
        }
        requestLayout();
        if (person) {
            ShimViews.push(ShimViews.SPLIT_COLLAPSED, control, pane, wanted ? 1 : 0, 0, 0, 0, null);
        }
    }

    private void animate(int pane, float to) {
        if (animators[pane] != null) {
            animators[pane].cancel();
        }
        ValueAnimator animator = ValueAnimator.ofFloat(shown[pane], to);
        animator.setDuration(300);
        animator.setInterpolator(EMPHASIZED);
        animator.addUpdateListener(update -> {
            shown[pane] = (float) update.getAnimatedValue();
            arrangeOverlay();
        });
        animators[pane] = animator;
        animator.start();
    }

    private void closeOverlays() {
        for (int pane = 0; pane < count; pane++) {
            if (side(pane) && !collapsed[pane]) {
                setCollapsed(pane, true, true);
            }
        }
    }

    /** Back closes an open overlay pane. */
    boolean back() {
        if (!overlay || !isShown()) {
            return false;
        }
        for (int pane = count - 1; pane >= 0; pane--) {
            if (side(pane) && !collapsed[pane]) {
                setCollapsed(pane, true, true);
                return true;
            }
        }
        return false;
    }

    private int clamp(int pane, int pixels, int available) {
        int low = Shim.pixels(minimum[pane]);
        int high = (int) Math.min(Shim.pixels(Math.min(maximum[pane], 1.0e6)), (long) available);
        return Math.max(Math.min(low, available), Math.min(pixels, high));
    }

    private int sideWidth(int pane, int available) {
        int wanted = chosen[pane] > 0 ? chosen[pane] : Shim.pixels(preferred[pane] > 0.0 ? preferred[pane] : minimum[pane]);
        return clamp(pane, wanted, available);
    }

    @Override
    protected void onMeasure(int widthSpec, int heightSpec) {
        int width = MeasureSpec.getSize(widthSpec);
        int height = MeasureSpec.getSize(heightSpec);
        setMeasuredDimension(width, height);
        int inner = Math.max(0, height - top);
        double needed = 0.0;
        for (int pane = 0; pane < count; pane++) {
            needed += minimum[pane];
        }
        boolean narrow = Shim.points(width) < needed;
        if (!decided || narrow != overlay) {
            switchMode(narrow);
        }
        int sides = 0;
        for (int pane = 0; pane < count; pane++) {
            if (!side(pane)) {
                continue;
            }
            int limit = overlay ? width - Shim.pixels(56) : width - sides - Shim.pixels(minimum[CONTENT]);
            if (!overlay && pane == SIDEBAR && side(INSPECTOR) && !collapsed[INSPECTOR]) {
                limit -= Shim.pixels(minimum[INSPECTOR]);
            }
            laid[pane] = sideWidth(pane, Math.max(0, limit));
            if (!overlay && !collapsed[pane]) {
                sides += laid[pane];
            }
        }
        laid[CONTENT] = overlay ? width : Math.max(0, width - sides);
        for (int pane = 0; pane < count; pane++) {
            panes[pane].measure(MeasureSpec.makeMeasureSpec(laid[pane], MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(inner, MeasureSpec.EXACTLY));
            if (handles[pane] != null) {
                handles[pane].measure(MeasureSpec.makeMeasureSpec(Shim.pixels(ShimViews.TOUCH_TARGET), MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(inner, MeasureSpec.EXACTLY));
            }
        }
        scrim.measure(MeasureSpec.makeMeasureSpec(width, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(inner, MeasureSpec.EXACTLY));
    }

    /* Entering the narrow layout folds the side panes away, as a person would expect on a phone. */
    private void switchMode(boolean narrow) {
        boolean first = !decided;
        decided = true;
        overlay = narrow;
        for (int pane = 0; pane < count; pane++) {
            if (!side(pane)) {
                continue;
            }
            if (animators[pane] != null) {
                animators[pane].cancel();
            }
            if (narrow && !collapsed[pane]) {
                collapsed[pane] = true;
                folded[pane] = true;
                if (!first && !quietLayout) {
                    ShimViews.push(ShimViews.SPLIT_COLLAPSED, control, pane, 1, 0, 0, 0, null);
                }
            } else if (!narrow && folded[pane]) {
                folded[pane] = false;
                collapsed[pane] = false;
                if (!quietLayout) {
                    ShimViews.push(ShimViews.SPLIT_COLLAPSED, control, pane, 0, 0, 0, 0, null);
                }
            }
            shown[pane] = collapsed[pane] ? 0.0f : 1.0f;
            panes[pane].setElevation(narrow ? Shim.pixels(16) : 0.0f);
        }
    }

    @Override
    protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
        int width = right - left;
        int height = bottom - top;
        int y = this.top;
        if (overlay) {
            panes[CONTENT].layout(0, y, width, height);
            scrim.layout(0, y, width, height);
            for (int pane = 0; pane < count; pane++) {
                if (!side(pane)) {
                    continue;
                }
                int x = pane == SIDEBAR ? 0 : width - laid[pane];
                panes[pane].layout(x, y, x + laid[pane], height);
                handles[pane].setVisibility(View.GONE);
            }
            arrangeOverlay();
        } else {
            scrim.setVisibility(View.GONE);
            int x = 0;
            if (side(SIDEBAR)) {
                place(SIDEBAR, x, y, height);
                x += collapsed[SIDEBAR] ? 0 : laid[SIDEBAR];
            }
            panes[CONTENT].layout(x, y, x + laid[CONTENT], height);
            panes[CONTENT].setTranslationX(0.0f);
            x += laid[CONTENT];
            if (side(INSPECTOR)) {
                place(INSPECTOR, x, y, height);
            }
            reportPanes();
        }
        for (int pane = 0; pane < count; pane++) {
            int now = side(pane) && collapsed[pane] ? 0 : laid[pane];
            if (now != reported[pane]) {
                reported[pane] = now;
                if (!quietLayout) {
                    ShimViews.push(ShimViews.SPLIT_RESIZED, control, pane, 0, Shim.points(now), 0, 0, null);
                }
            }
        }
        quietLayout = false;
    }

    /* The scrim covers the content while a side pane is sliding or open.
     * A moving pane takes its own drag until it settles. */
    private void reportPanes() {
        for (int pane = 0; pane < count; pane++) {
            FrameLayout frame = panes[pane];
            boolean exposed = frame.getVisibility() == VISIBLE && hosts[pane].getVisibility() == VISIBLE;
            if (overlay) {
                exposed &= side(pane) ? shown[pane] == 1.0f : scrim.getVisibility() != VISIBLE;
            }
            hosts[pane].reportFrame(frame.getLeft(), frame.getTop(), exposed);
        }
    }

    private void place(int pane, int x, int y, int height) {
        FrameLayout view = panes[pane];
        boolean hidden = collapsed[pane];
        view.setVisibility(hidden ? View.INVISIBLE : View.VISIBLE);
        view.setTranslationX(0.0f);
        view.layout(x, y, x + laid[pane], height);
        Handle handle = handles[pane];
        handle.setVisibility(hidden ? View.GONE : View.VISIBLE);
        int edge = pane == SIDEBAR ? x + laid[pane] : x;
        int half = handle.getMeasuredWidth() / 2;
        handle.layout(edge - half, y, edge + half, height);
    }

    /* Overlay panes slide by translation only: the content under them is not laid out again. */
    private void arrangeOverlay() {
        if (!overlay) {
            return;
        }
        float most = 0.0f;
        for (int pane = 0; pane < count; pane++) {
            if (!side(pane)) {
                continue;
            }
            float hidden = (1.0f - shown[pane]) * laid[pane];
            panes[pane].setTranslationX(pane == SIDEBAR ? -hidden : hidden);
            panes[pane].setVisibility(shown[pane] > 0.0f ? View.VISIBLE : View.INVISIBLE);
            most = Math.max(most, shown[pane]);
        }
        scrim.setAlpha(most);
        scrim.setVisibility(most > 0.0f ? View.VISIBLE : View.GONE);
        reportPanes();
    }

    @Override
    public boolean onInterceptTouchEvent(MotionEvent event) {
        if (!overlay) {
            return false;
        }
        float x = event.getX();
        int edge = Shim.pixels(20);
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                dragging = -1;
                dragStart = x;
                if (event.getY() < top) {
                    return false;
                }
                if (side(SIDEBAR) && collapsed[SIDEBAR] && x < edge) {
                    begin(SIDEBAR, x);
                } else if (side(INSPECTOR) && collapsed[INSPECTOR] && x > getWidth() - edge) {
                    begin(INSPECTOR, x);
                } else if (side(SIDEBAR) && !collapsed[SIDEBAR]) {
                    begin(SIDEBAR, x);
                    dragging = -2 - SIDEBAR;
                } else if (side(INSPECTOR) && !collapsed[INSPECTOR]) {
                    begin(INSPECTOR, x);
                    dragging = -2 - INSPECTOR;
                }
                return false;
            case MotionEvent.ACTION_MOVE: {
                /* A swipe back over an open pane is taken once it is clearly horizontal. */
                if (dragging <= -2) {
                    int pane = -2 - dragging;
                    float moved = pane == SIDEBAR ? dragStart - x : x - dragStart;
                    if (moved > ViewConfiguration.get(getContext()).getScaledTouchSlop()) {
                        dragging = pane;
                        return true;
                    }
                    return false;
                }
                return dragging >= 0;
            }
            default:
                return false;
        }
    }

    private void begin(int pane, float x) {
        dragging = pane;
        dragStart = x;
        dragFrom = shown[pane];
        if (animators[pane] != null) {
            animators[pane].cancel();
        }
        if (velocity != null) {
            velocity.recycle();
        }
        velocity = VelocityTracker.obtain();
    }

    @Override
    public boolean onTouchEvent(MotionEvent event) {
        if (!overlay || dragging < 0) {
            return false;
        }
        int pane = dragging;
        if (velocity != null) {
            velocity.addMovement(event);
        }
        float moved = event.getX() - dragStart;
        float fraction = laid[pane] == 0 ? 0.0f : (pane == SIDEBAR ? moved : -moved) / laid[pane];
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_MOVE:
                shown[pane] = Math.max(0.0f, Math.min(1.0f, dragFrom + fraction));
                arrangeOverlay();
                return true;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL: {
                float speed = 0.0f;
                if (velocity != null) {
                    velocity.computeCurrentVelocity(1000);
                    speed = (pane == SIDEBAR ? 1.0f : -1.0f) * velocity.getXVelocity();
                    velocity.recycle();
                    velocity = null;
                }
                boolean open = Math.abs(speed) > Shim.pixels(400) ? speed > 0 : shown[pane] > 0.5f;
                dragging = -1;
                if (open == !collapsed[pane]) {
                    animate(pane, open ? 1.0f : 0.0f);
                } else {
                    setCollapsed(pane, !open, true);
                }
                return true;
            }
            default:
                return true;
        }
    }

    /** The drag handle between a side pane and the content, side by side: a line, and a pill a finger takes. */
    private final class Handle extends View {
        private final int pane;
        private final Paint line = new Paint();
        private final Paint pill = new Paint(Paint.ANTI_ALIAS_FLAG);
        private float downX;
        private int downWidth;
        private boolean held;

        Handle(Context context, int pane) {
            super(context);
            this.pane = pane;
            line.setColor(ShimViews.lineColor());
            pill.setColor((ShimViews.textColor() & 0x00FFFFFF) | 0x66000000);
            setContentDescription("Resize");
        }

        private boolean onPill(float y) {
            float middle = getHeight() / 2.0f;
            return Math.abs(y - middle) <= Shim.pixels(ShimViews.TOUCH_TARGET);
        }

        @Override
        protected void onDraw(Canvas canvas) {
            float x = getWidth() / 2.0f;
            canvas.drawRect(x - Shim.pixels(0.5), 0, x + Shim.pixels(0.5), getHeight(), line);
            float half = Shim.pixels(held ? 28 : 24);
            float middle = getHeight() / 2.0f;
            canvas.drawRoundRect(x - Shim.pixels(2), middle - half, x + Shim.pixels(2), middle + half, Shim.pixels(2), Shim.pixels(2), pill);
        }

        @Override
        public boolean dispatchTouchEvent(MotionEvent event) {
            if (event.getActionMasked() == MotionEvent.ACTION_DOWN && !onPill(event.getY())) {
                return false;
            }
            return super.dispatchTouchEvent(event);
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    downX = event.getRawX();
                    downWidth = laid[pane];
                    held = true;
                    getParent().requestDisallowInterceptTouchEvent(true);
                    invalidate();
                    return true;
                case MotionEvent.ACTION_MOVE: {
                    float moved = event.getRawX() - downX;
                    int wanted = downWidth + (int) (pane == SIDEBAR ? moved : -moved);
                    int limit = ShimSplit.this.getWidth() - Shim.pixels(minimum[CONTENT]);
                    chosen[pane] = clamp(pane, wanted, Math.max(0, limit));
                    ShimSplit.this.requestLayout();
                    return true;
                }
                default:
                    held = false;
                    invalidate();
                    return true;
            }
        }
    }

    /* ---- Navigation list ----------------------------------------------- */

    private static final class Item {
        final int id;
        final int parent;
        String label;
        final String symbol;
        int depth;
        boolean header;

        Item(int id, int parent, String label, String symbol) {
            this.id = id;
            this.parent = parent;
            this.label = label;
            this.symbol = symbol;
        }
    }

    /** The sidebar's items, depth first; an item with children is a section header. Two row types, each recycled. */
    private final class Navigation extends BaseAdapter {
        final ArrayList<Item> added = new ArrayList<>();
        final ArrayList<Item> rows = new ArrayList<>();
        final SparseArray<Item> byId = new SparseArray<>();
        int selected = -1;

        void flatten() {
            rows.clear();
            for (Item item : added) {
                item.header = false;
            }
            for (Item item : added) {
                Item parent = byId.get(item.parent);
                if (parent != null) {
                    parent.header = true;
                }
            }
            for (Item item : added) {
                if (byId.get(item.parent) == null) {
                    walk(item, 0);
                }
            }
            notifyDataSetChanged();
        }

        private void walk(Item item, int depth) {
            item.depth = depth;
            rows.add(item);
            for (Item child : added) {
                if (child.parent == item.id && child != item) {
                    walk(child, depth + 1);
                }
            }
        }

        int rowOf(int id) {
            for (int row = 0; row < rows.size(); row++) {
                if (rows.get(row).id == id) {
                    return row;
                }
            }
            return -1;
        }

        @Override
        public int getCount() {
            return rows.size();
        }

        @Override
        public Object getItem(int row) {
            return rows.get(row);
        }

        @Override
        public long getItemId(int row) {
            return rows.get(row).id;
        }

        @Override
        public boolean hasStableIds() {
            return true;
        }

        @Override
        public int getViewTypeCount() {
            return 2;
        }

        @Override
        public int getItemViewType(int row) {
            return rows.get(row).header ? 1 : 0;
        }

        @Override
        public boolean isEnabled(int row) {
            return !rows.get(row).header;
        }

        @Override
        public View getView(int row, View recycled, ViewGroup parent) {
            Item item = rows.get(row);
            TextView view = (TextView) recycled;
            if (view == null) {
                view = item.header ? header(parent.getContext()) : entry(parent.getContext());
            }
            if (!view.getText().toString().equals(item.label)) {
                view.setText(item.label);
            }
            int start = Shim.pixels(item.header ? 28 : 16 + 12 * Math.max(0, item.depth - 1)) + Shim.pixels(12);
            if (view.getPaddingStart() != start) {
                view.setPaddingRelative(start, 0, Shim.pixels(24), 0);
            }
            Object tag = view.getTag();
            if (!item.header && (tag == null || !tag.equals(item.symbol))) {
                view.setTag(item.symbol);
                Drawable symbol = ShimViews.symbol(item.symbol, 24.0);
                view.setCompoundDrawablesRelativeWithIntrinsicBounds(symbol, null, null, null);
            }
            return view;
        }

        private TextView header(Context context) {
            TextView view = new TextView(context);
            view.setMinHeight(Shim.pixels(ShimViews.TOUCH_TARGET));
            view.setGravity(Gravity.CENTER_VERTICAL);
            view.setTextSize(14);
            view.setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL));
            view.setTextColor((ShimViews.textColor() & 0x00FFFFFF) | 0xB3000000);
            view.setAccessibilityHeading(true);
            return view;
        }

        private TextView entry(Context context) {
            TextView view = new TextView(context);
            // Single line first: setSingleLine sets a one-line minimum that would replace the 56 dp one.
            view.setSingleLine(true);
            view.setMinHeight(Shim.pixels(56));
            view.setGravity(Gravity.CENTER_VERTICAL);
            view.setTextSize(14);
            view.setCompoundDrawablePadding(Shim.pixels(12));
            view.setTextColor(ShimViews.textColor());
            int accent = ShimViews.color(android.R.attr.colorControlActivated, 0xFF6750A4);
            GradientDrawable indicator = new GradientDrawable();
            indicator.setCornerRadius(Shim.pixels(28));
            indicator.setColor((accent & 0x00FFFFFF) | 0x3D000000);
            StateListDrawable states = new StateListDrawable();
            states.addState(new int[] {android.R.attr.state_activated}, new InsetDrawable(indicator, Shim.pixels(12), 0, Shim.pixels(12), 0));
            states.addState(new int[] {}, new ColorDrawable(0));
            GradientDrawable mask = new GradientDrawable();
            mask.setCornerRadius(Shim.pixels(28));
            mask.setColor(0xFFFFFFFF);
            ColorStateList ripple = ShimViews.colors(android.R.attr.colorControlHighlight, 0x33000000);
            view.setBackground(new RippleDrawable(ripple, states, new InsetDrawable(mask, Shim.pixels(12), 0, Shim.pixels(12), 0)));
            return view;
        }
    }

    void addItem(int item, int parent, String label, String symbol) {
        if (!side(SIDEBAR)) {
            return;
        }
        if (navigation == null) {
            adapter = new Navigation();
            navigation = new ListView(getContext());
            navigation.setDivider(null);
            navigation.setSelector(new ColorDrawable(0));
            navigation.setChoiceMode(AbsListView.CHOICE_MODE_SINGLE);
            navigation.setAdapter(adapter);
            navigation.setPadding(0, Shim.pixels(12), 0, Shim.pixels(12));
            navigation.setClipToPadding(false);
            navigation.setOnItemClickListener((list, row, position, id) -> {
                Item chosenItem = adapter.rows.get(position);
                adapter.selected = chosenItem.id;
                ShimViews.push(ShimViews.SPLIT_ITEM, control, chosenItem.id, 0, 0, 0, 0, null);
                if (overlay) {
                    setCollapsed(SIDEBAR, true, true);
                }
            });
            panes[SIDEBAR].addView(navigation, new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
            hosts[SIDEBAR].setVisibility(View.GONE);
        }
        Item existing = adapter.byId.get(item);
        if (existing != null) {
            existing.label = label;
        } else {
            Item added = new Item(item, parent, label == null ? "" : label, symbol);
            adapter.added.add(added);
            adapter.byId.put(item, added);
        }
        adapter.flatten();
        selectItem(adapter.selected);
    }

    /** The sidebar's navigation list, or null. */
    ListView navigation() {
        return navigation;
    }

    void selectItem(int item) {
        if (adapter == null) {
            return;
        }
        adapter.selected = item;
        int row = adapter.rowOf(item);
        if (row >= 0) {
            navigation.setItemChecked(row, true);
        } else {
            navigation.clearChoices();
            navigation.requestLayout();
        }
    }
}
