/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.animation.ValueAnimator;
import android.content.Context;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.drawable.Drawable;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.animation.PathInterpolator;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageButton;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.util.ArrayList;

/**
 * A tab view: a strip of tabs over the selected tab's host. The strip is the
 * design of Material's TabLayout over framework views, since TabLayout is an
 * AndroidX library: a horizontal scroll view of tab views with an indicator
 * under the selected one that slides to the next. Pages fill the strip's
 * width when they fit; document tabs scroll, carry a close button, are
 * reordered by a long press and a drag, and may end with an add button.
 * Every tab, close and add target is at least 48 points.
 */
final class ShimTabs extends LinearLayout implements ShimViews.Composite {
    static final int DOCUMENTS = 0, PAGES = 1;
    private static final PathInterpolator EMPHASIZED = new PathInterpolator(0.2f, 0.0f, 0.0f, 1.0f);

    final Shim.Control control;
    final int style;
    private final HorizontalScrollView scroller;
    private final Strip strip;
    private final FrameLayout pages;
    private final ArrayList<Tab> tabs = new ArrayList<>();
    private final ImageButton add;
    private Tab selected;

    private final class Tab {
        final int id;
        final TabView view;
        final ShimViews.Host host;
        boolean closable;

        Tab(int id, String label, String symbol, boolean closable) {
            this.id = id;
            this.closable = closable;
            view = new TabView(getContext(), this, label, symbol);
            host = new ShimViews.Host(getContext(), control, id);
        }
    }

    ShimTabs(Context context, Shim.Control control, int style) {
        super(context);
        this.control = control;
        this.style = style;
        setOrientation(VERTICAL);
        scroller = new HorizontalScrollView(context);
        scroller.setHorizontalScrollBarEnabled(false);
        scroller.setFillViewport(style == PAGES);
        strip = new Strip(context);
        scroller.addView(strip, new FrameLayout.LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.MATCH_PARENT));
        LinearLayout bar = new LinearLayout(context);
        bar.setOrientation(HORIZONTAL);
        bar.setBackgroundColor(ShimViews.surface());
        bar.addView(scroller, new LayoutParams(0, LayoutParams.MATCH_PARENT, 1.0f));
        add = new ImageButton(context);
        add.setImageDrawable(ShimViews.symbol("add", 24.0));
        add.setBackground(ShimViews.drawable(android.R.attr.selectableItemBackgroundBorderless));
        add.setContentDescription("New tab");
        add.setVisibility(GONE);
        add.setOnClickListener(tapped -> ShimViews.push(ShimViews.TAB_ADD_REQUESTED, control, 0, 0, 0, 0, 0, null));
        int target = Shim.pixels(ShimViews.TOUCH_TARGET);
        bar.addView(add, new LayoutParams(target, target));
        addView(bar, new LayoutParams(LayoutParams.MATCH_PARENT, target));
        View line = new View(context);
        line.setBackgroundColor(ShimViews.lineColor());
        addView(line, new LayoutParams(LayoutParams.MATCH_PARENT, Math.max(1, Shim.pixels(0.5))));
        pages = new FrameLayout(context);
        addView(pages, new LayoutParams(LayoutParams.MATCH_PARENT, 0, 1.0f));
    }

    @Override
    public Shim.Window window() {
        return null;
    }

    @Override
    protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
        super.onLayout(changed, left, top, right, bottom);
        for (Tab tab : tabs) {
            reportPage(tab);
        }
    }

    private void reportPage(Tab tab) {
        tab.host.reportFrame(pages.getLeft() + tab.host.getLeft(), pages.getTop() + tab.host.getTop(), tab == selected);
    }

    @Override
    public void destroy() {
        for (Tab tab : tabs) {
            Shim.forget(tab.host.control.handle);
        }
    }

    private Tab find(int id) {
        for (Tab tab : tabs) {
            if (tab.id == id) {
                return tab;
            }
        }
        return null;
    }

    int insert(int index, int id, String label, String symbol, boolean closable) {
        if (find(id) != null) {
            return find(id).host.control.handle;
        }
        Tab tab = new Tab(id, label == null ? "" : label, symbol, closable && style == DOCUMENTS);
        int at = Math.max(0, Math.min(index, tabs.size()));
        tabs.add(at, tab);
        strip.addView(tab.view, at, tabParams());
        tab.host.setVisibility(INVISIBLE);
        pages.addView(tab.host, new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
        if (selected == null) {
            select(id, false);
        }
        return tab.host.control.handle;
    }

    private LayoutParams tabParams() {
        if (style == PAGES) {
            return new LayoutParams(0, LayoutParams.MATCH_PARENT, 1.0f);
        }
        return new LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.MATCH_PARENT);
    }

    void remove(int id) {
        Tab tab = find(id);
        if (tab == null) {
            return;
        }
        int index = tabs.indexOf(tab);
        tabs.remove(tab);
        strip.removeView(tab.view);
        pages.removeView(tab.host);
        Shim.forget(tab.host.control.handle);
        if (selected == tab) {
            selected = null;
            if (!tabs.isEmpty()) {
                select(tabs.get(Math.min(index, tabs.size() - 1)).id, false);
            }
        }
        strip.invalidate();
    }

    void select(int id, boolean person) {
        Tab tab = find(id);
        if (tab == null || tab == selected) {
            return;
        }
        Tab previous = selected;
        selected = tab;
        for (Tab each : tabs) {
            each.view.setSelected(each == tab);
            each.host.setVisibility(each == tab ? VISIBLE : INVISIBLE);
            if (isLaidOut() && (each == previous || each == tab)) {
                reportPage(each);
            }
        }
        strip.slide(previous, tab);
        scroller.post(() -> {
            int left = tab.view.getLeft();
            int right = tab.view.getRight();
            if (left < scroller.getScrollX() || right > scroller.getScrollX() + scroller.getWidth()) {
                scroller.smoothScrollTo(Math.max(0, left - Shim.pixels(48)), 0);
            }
        });
        if (person) {
            ShimViews.push(ShimViews.TAB_SELECTED, control, id, 0, 0, 0, 0, null);
        }
    }

    void setLabel(int id, String label) {
        Tab tab = find(id);
        if (tab != null) {
            tab.view.setLabel(label == null ? "" : label);
        }
    }

    /** A tab's view and its close button, and the add button, or null. */
    View tabView(int id) {
        Tab tab = find(id);
        return tab == null ? null : tab.view;
    }

    View closeButton(int id) {
        Tab tab = find(id);
        return tab == null ? null : tab.view.close;
    }

    View addButton() {
        return add;
    }

    void setAddButton(boolean shown) {
        add.setVisibility(shown ? VISIBLE : GONE);
    }

    /** The row of tabs, which draws the indicator under the selected one. */
    private final class Strip extends LinearLayout {
        private final Paint indicator = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF from = new RectF();
        private final RectF to = new RectF();
        private float progress = 1.0f;
        private ValueAnimator animator;
        /* A tab being dragged to a new place, and where the finger was. */
        private Tab dragged;
        private float lastX;

        Strip(Context context) {
            super(context);
            setOrientation(HORIZONTAL);
            setWillNotDraw(false);
            indicator.setColor(ShimViews.color(android.R.attr.colorControlActivated, 0xFF6750A4));
        }

        void slide(Tab previous, Tab next) {
            if (animator != null) {
                animator.cancel();
            }
            if (previous == null || previous.view.getWidth() == 0) {
                progress = 1.0f;
                invalidate();
                return;
            }
            from.set(previous.view.getLeft(), 0, previous.view.getRight(), 0);
            progress = 0.0f;
            animator = ValueAnimator.ofFloat(0.0f, 1.0f);
            animator.setDuration(250);
            animator.setInterpolator(EMPHASIZED);
            animator.addUpdateListener(update -> {
                progress = (float) update.getAnimatedValue();
                invalidate();
            });
            animator.start();
        }

        @Override
        protected void dispatchDraw(Canvas canvas) {
            super.dispatchDraw(canvas);
            if (selected == null || selected.view.getWidth() == 0) {
                return;
            }
            to.set(selected.view.getLeft() + selected.view.getTranslationX(), 0, selected.view.getRight() + selected.view.getTranslationX(), 0);
            float left = from.left + (to.left - from.left) * progress;
            float right = from.right + (to.right - from.right) * progress;
            if (progress >= 1.0f) {
                left = to.left;
                right = to.right;
            }
            float inset = Shim.pixels(style == PAGES ? 0 : 8);
            float height = Shim.pixels(3);
            canvas.drawRoundRect(left + inset, getHeight() - height, right - inset, getHeight() + height, height, height, indicator);
        }

        void beginDrag(Tab tab, float x) {
            dragged = tab;
            lastX = x;
            tab.view.setElevation(Shim.pixels(4));
            getParent().requestDisallowInterceptTouchEvent(true);
        }

        @Override
        public boolean onInterceptTouchEvent(MotionEvent event) {
            return dragged != null;
        }

        @Override
        public boolean onTouchEvent(MotionEvent event) {
            if (dragged == null) {
                return false;
            }
            switch (event.getActionMasked()) {
                case MotionEvent.ACTION_MOVE: {
                    float moved = event.getX() - lastX;
                    lastX = event.getX();
                    TabView view = dragged.view;
                    view.setTranslationX(view.getTranslationX() + moved);
                    int index = tabs.indexOf(dragged);
                    float centre = view.getLeft() + view.getTranslationX() + view.getWidth() / 2.0f;
                    if (index + 1 < tabs.size() && centre > tabs.get(index + 1).view.getLeft() + tabs.get(index + 1).view.getWidth() / 2.0f) {
                        swap(index, index + 1);
                    } else if (index > 0 && centre < tabs.get(index - 1).view.getLeft() + tabs.get(index - 1).view.getWidth() / 2.0f) {
                        swap(index, index - 1);
                    }
                    invalidate();
                    return true;
                }
                case MotionEvent.ACTION_UP:
                case MotionEvent.ACTION_CANCEL: {
                    Tab tab = dragged;
                    dragged = null;
                    tab.view.setElevation(0.0f);
                    tab.view.animate().translationX(0.0f).setDuration(150).setUpdateListener(update -> invalidate()).start();
                    ShimViews.push(ShimViews.TAB_MOVED, control, tab.id, tabs.indexOf(tab), 0, 0, 0, null);
                    return true;
                }
                default:
                    return true;
            }
        }

        /* Moves the dragged tab past its neighbour, keeping it under the finger. */
        private void swap(int index, int other) {
            Tab tab = tabs.get(index);
            int before = tab.view.getLeft();
            tabs.remove(index);
            tabs.add(other, tab);
            removeView(tab.view);
            addView(tab.view, other, tabParams());
            measure(MeasureSpec.makeMeasureSpec(getWidth(), MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(getHeight(), MeasureSpec.EXACTLY));
            layout(getLeft(), getTop(), getRight(), getBottom());
            tab.view.setTranslationX(tab.view.getTranslationX() + before - tab.view.getLeft());
        }
    }

    /** One tab: an optional symbol, its label and, for a closable document, a close button. */
    private final class TabView extends LinearLayout {
        private final Tab tab;
        private final TextView label;
        private final ImageButton close;

        TabView(Context context, Tab tab, String text, String symbol) {
            super(context);
            this.tab = tab;
            setOrientation(HORIZONTAL);
            setGravity(Gravity.CENTER);
            setMinimumWidth(Shim.pixels(style == PAGES ? ShimViews.TOUCH_TARGET : 90));
            setMinimumHeight(Shim.pixels(ShimViews.TOUCH_TARGET));
            setBackground(ShimViews.drawable(android.R.attr.selectableItemBackground));
            setPaddingRelative(Shim.pixels(16), 0, Shim.pixels(tab.closable ? 4 : 16), 0);
            setFocusable(true);
            Drawable icon = ShimViews.symbol(symbol, 20.0);
            if (icon != null) {
                ImageView image = new ImageView(context);
                image.setImageDrawable(icon);
                LayoutParams params = new LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.WRAP_CONTENT);
                params.setMarginEnd(Shim.pixels(8));
                addView(image, params);
            }
            label = new TextView(context);
            label.setSingleLine(true);
            label.setEllipsize(TextUtils.TruncateAt.END);
            label.setMaxWidth(Shim.pixels(200));
            label.setTextSize(14);
            label.setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL));
            label.setText(text);
            // The clickable tab owns the name and selection. Keep the close button separate.
            label.setImportantForAccessibility(IMPORTANT_FOR_ACCESSIBILITY_NO);
            addView(label);
            close = new ImageButton(context);
            close.setImageDrawable(ShimViews.symbol("close", 18.0));
            close.setBackground(ShimViews.drawable(android.R.attr.selectableItemBackgroundBorderless));
            close.setContentDescription("Close " + text);
            close.setFocusable(false);
            close.setOnClickListener(tapped -> ShimViews.push(ShimViews.TAB_CLOSE_REQUESTED, control, tab.id, 0, 0, 0, 0, null));
            int target = Shim.pixels(ShimViews.TOUCH_TARGET);
            addView(close, new LayoutParams(target, target));
            close.setVisibility(tab.closable ? VISIBLE : GONE);
            setOnClickListener(tapped -> select(tab.id, true));
            if (style == DOCUMENTS) {
                setOnLongClickListener(held -> {
                    strip.beginDrag(tab, getLeft() + getTranslationX() + getWidth() / 2.0f);
                    performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS);
                    return true;
                });
            }
            refreshColour();
        }

        void setLabel(String text) {
            if (!TextUtils.equals(label.getText(), text)) {
                label.setText(text);
                close.setContentDescription("Close " + text);
            }
        }

        @Override
        public void setSelected(boolean chosen) {
            super.setSelected(chosen);
            refreshColour();
        }

        private void refreshColour() {
            int text = ShimViews.textColor();
            label.setTextColor(isSelected() ? ShimViews.color(android.R.attr.colorControlActivated, text) : (text & 0x00FFFFFF) | 0xB3000000);
        }

        @Override
        @SuppressWarnings("deprecation")
        public void onInitializeAccessibilityNodeInfo(AccessibilityNodeInfo info) {
            super.onInitializeAccessibilityNodeInfo(info);
            info.setClassName("android.app.ActionBar$Tab");
            info.setText(label.getText());
            info.setSelected(isSelected());
            info.setCollectionItemInfo(AccessibilityNodeInfo.CollectionItemInfo.obtain(0, 1, tabs.indexOf(tab), 1, false, isSelected()));
        }
    }
}
