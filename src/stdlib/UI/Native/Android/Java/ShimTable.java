/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.content.Context;
import android.graphics.drawable.ColorDrawable;
import android.graphics.drawable.Drawable;
import android.graphics.drawable.StateListDrawable;
import android.text.TextUtils;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.AbsListView;
import android.widget.BaseAdapter;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.TextView;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.BitSet;

/**
 * A table, list or outline whose rows BTRC keeps (../Shim/ShimViews.h).
 *
 * The rows are a framework ListView: its recycle bin keeps one pool of row
 * views per view type (a leaf row, and an outline row with an expander), and
 * a row view is bound to an index when it scrolls in. Binding sets only what
 * differs from what the view shows, and a cell's text view has a fixed size,
 * so a new text redraws it without laying the row out again.
 *
 * Cells live in a ring of row slots, a power of two at least four times the
 * rows on screen, the slot of row r at r mod the ring: memory is the same for
 * ten rows or ten million. The table asks BTRC for the rows on screen with
 * TABLE_VISIBLE, plus a screenful ahead in the direction of motion, and only
 * when one of them is missing or stale; BTRC's cells arrive in one batch per
 * turn of its loop (AndroidViews.c). A row whose cells have not arrived shows
 * empty and fills in place.
 */
final class ShimTable extends FrameLayout implements ShimViews.Composite {
    static final int RESIZABLE = 1, SORTABLE = 2, EDITABLE = 4, CHECK_BOX = 8;

    final Shim.Control control;
    final boolean outline;
    private final ArrayList<Column> columns = new ArrayList<>();
    private final HorizontalScrollView scroller;
    private final LinearLayout body;
    private final LinearLayout header;
    final ListView list;
    private final Rows adapter = new Rows();
    private int rowCount;
    private Cells[] ring = new Cells[0];
    private final BitSet selection = new BitSet();
    private int nextSelectedIndex;
    private int nextSelectedRow;
    private boolean picking;
    private int sortColumn = -1;
    private boolean ascending = true;
    private int askedFirst = -1;
    private int askedCount;
    private int lastFirst;
    private int direction;
    private boolean askPosted;
    private int version;
    private final int rowHeight;
    /* The cell being edited, and the editor over it. */
    private EditText editor;
    private int editRow = -1;
    private int editColumn = -1;
    /* Where the last press on a row was, across the row, to find its column. */
    private float pressX;
    /* How often a row was bound, and how many row views were made, for the frame-path tests. */
    int binds;
    int rowViewsMade;

    /** One column: the caller's number, its title, width in pixels and flags. */
    private static final class Column {
        final int id;
        String title;
        int width;
        final int flags;
        TextView heading;

        Column(int id, String title, int width, int flags) {
            this.id = id;
            this.title = title;
            this.width = width;
            this.flags = flags;
        }
    }

    /** One row's slot in the ring. */
    private static final class Cells {
        int row = -1;
        boolean stale;
        String[] text = new String[0];
        String[] symbol = new String[0];
        boolean[] checked = new boolean[0];
        int depth;
        boolean expandable;
        boolean expanded;

        void reset(int row, int width) {
            this.row = row;
            stale = false;
            if (text.length != width) {
                text = new String[width];
                symbol = new String[width];
                checked = new boolean[width];
            } else {
                java.util.Arrays.fill(text, null);
                java.util.Arrays.fill(symbol, null);
                java.util.Arrays.fill(checked, false);
            }
            depth = 0;
            expandable = false;
            expanded = false;
        }

        void widen(int width) {
            if (text.length < width) {
                text = java.util.Arrays.copyOf(text, width);
                symbol = java.util.Arrays.copyOf(symbol, width);
                checked = java.util.Arrays.copyOf(checked, width);
            }
        }
    }

    ShimTable(Context context, Shim.Control control, boolean outline) {
        super(context);
        this.control = control;
        this.outline = outline;
        TextView probe = new TextView(context);
        rowHeight = Math.max(Shim.pixels(ShimViews.TOUCH_TARGET), (int) Math.ceil(probe.getPaint().getFontSpacing()) + Shim.pixels(24));
        growRing(64);
        scroller = new HorizontalScrollView(context);
        scroller.setFillViewport(true);
        scroller.setHorizontalScrollBarEnabled(true);
        body = new LinearLayout(context);
        body.setOrientation(LinearLayout.VERTICAL);
        header = new LinearLayout(context);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setVisibility(View.GONE);
        list = new ListView(context);
        list.setAdapter(adapter);
        list.setDivider(new ColorDrawable(ShimViews.lineColor()));
        list.setDividerHeight(Math.max(1, Shim.pixels(0.5)));
        list.setFastScrollEnabled(true);
        list.setChoiceMode(AbsListView.CHOICE_MODE_NONE);
        list.setOnItemClickListener((parent, view, position, id) -> clicked(position));
        list.setOnItemLongClickListener((parent, view, position, id) -> pick(position));
        list.setOnScrollListener(new AbsListView.OnScrollListener() {
            @Override
            public void onScrollStateChanged(AbsListView view, int state) {
                if (state != SCROLL_STATE_IDLE) {
                    endEdit(true);
                }
            }

            @Override
            public void onScroll(AbsListView view, int first, int visible, int total) {
                if (first != lastFirst) {
                    direction = first > lastFirst ? 1 : -1;
                    lastFirst = first;
                }
                ask();
            }
        });
        list.setOnKeyListener((view, code, event) -> {
            if (event.getAction() == KeyEvent.ACTION_DOWN && (code == KeyEvent.KEYCODE_DPAD_UP || code == KeyEvent.KEYCODE_DPAD_DOWN)) {
                list.post(() -> {
                    int focused = list.getSelectedItemPosition();
                    if (focused >= 0 && !(selection.cardinality() == 1 && selection.get(focused))) {
                        selection.clear();
                        selection.set(focused);
                        refreshSelection();
                        ShimViews.push(ShimViews.TABLE_SELECTION, control, 0, 0, 0, 0, 0, null);
                    }
                });
            }
            return false;
        });
        body.addView(header, new LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, Shim.pixels(ShimViews.TOUCH_TARGET)));
        body.addView(list, new LinearLayout.LayoutParams(LayoutParams.MATCH_PARENT, 0, 1.0f));
        scroller.addView(body, new FrameLayout.LayoutParams(LayoutParams.WRAP_CONTENT, LayoutParams.MATCH_PARENT));
        addView(scroller, new FrameLayout.LayoutParams(LayoutParams.MATCH_PARENT, LayoutParams.MATCH_PARENT));
    }

    @Override
    public Shim.Window window() {
        return null;
    }

    @Override
    public void destroy() {
        endEdit(false);
    }

    /* ---- Columns ------------------------------------------------------- */

    private int columnIndex(int id) {
        for (int index = 0; index < columns.size(); index++) {
            if (columns.get(index).id == id) {
                return index;
            }
        }
        return -1;
    }

    private int totalWidth() {
        int total = 0;
        for (Column column : columns) {
            total += column.width;
        }
        return total;
    }

    /* Column widths as laid out: the last one takes what is left of the view. */
    private int laidWidth(int index, int available) {
        Column column = columns.get(index);
        if (index != columns.size() - 1) {
            return column.width;
        }
        return Math.max(column.width, available - (totalWidth() - column.width));
    }

    void addColumn(int id, String title, double width, int flags) {
        if (columnIndex(id) >= 0) {
            return;
        }
        Column column = new Column(id, title == null ? "" : title, Shim.pixels(width > 0.0 ? width : 120.0), flags);
        columns.add(column);
        column.heading = heading(column);
        header.addView(column.heading, new LinearLayout.LayoutParams(column.width, LayoutParams.MATCH_PARENT));
        boolean titled = false;
        for (Column each : columns) {
            titled |= !each.title.isEmpty();
        }
        header.setVisibility(titled ? View.VISIBLE : View.GONE);
        for (Cells cells : ring) {
            cells.widen(columns.size());
        }
        version++;
        adapter.notifyDataSetChanged();
        requestLayout();
    }

    private TextView heading(final Column column) {
        final TextView view = new TextView(getContext());
        view.setText(column.title);
        view.setSingleLine(true);
        view.setEllipsize(TextUtils.TruncateAt.END);
        view.setGravity(Gravity.CENTER_VERTICAL);
        view.setPaddingRelative(Shim.pixels(16), 0, Shim.pixels(16), 0);
        view.setTextSize(14);
        view.setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL));
        view.setTextColor((ShimViews.textColor() & 0x00FFFFFF) | 0xB3000000);
        view.setAccessibilityHeading(true);
        view.setCompoundDrawablePadding(Shim.pixels(4));
        if ((column.flags & SORTABLE) != 0) {
            view.setBackground(ShimViews.drawable(android.R.attr.selectableItemBackground));
            view.setOnClickListener(tapped -> {
                boolean up = column.id == sortColumn ? !ascending : true;
                ShimViews.push(ShimViews.TABLE_SORT, control, column.id, up ? 1 : 0, 0, 0, 0, null);
            });
        }
        if ((column.flags & RESIZABLE) != 0) {
            view.setOnTouchListener(new View.OnTouchListener() {
                private float downX;
                private int downWidth;
                private boolean resizing;

                @Override
                public boolean onTouch(View touched, MotionEvent event) {
                    switch (event.getActionMasked()) {
                        case MotionEvent.ACTION_DOWN:
                            resizing = event.getX() > touched.getWidth() - Shim.pixels(24);
                            downX = event.getRawX();
                            downWidth = column.width;
                            if (resizing) {
                                touched.getParent().requestDisallowInterceptTouchEvent(true);
                            }
                            return resizing;
                        case MotionEvent.ACTION_MOVE:
                            if (resizing) {
                                column.width = Math.max(Shim.pixels(ShimViews.TOUCH_TARGET), downWidth + (int) (event.getRawX() - downX));
                                relayoutColumns();
                            }
                            return resizing;
                        default:
                            boolean was = resizing;
                            resizing = false;
                            return was;
                    }
                }
            });
        }
        return view;
    }

    private void relayoutColumns() {
        int available = scroller.getWidth();
        for (int index = 0; index < columns.size(); index++) {
            Column column = columns.get(index);
            ViewGroup.LayoutParams params = column.heading.getLayoutParams();
            params.width = laidWidth(index, available);
            column.heading.setLayoutParams(params);
        }
        version++;
        for (int child = 0; child < list.getChildCount(); child++) {
            list.getChildAt(child).requestLayout();
        }
        body.requestLayout();
    }

    @Override
    protected void onMeasure(int widthSpec, int heightSpec) {
        int width = MeasureSpec.getSize(widthSpec);
        int wanted = Math.max(width, totalWidth());
        ViewGroup.LayoutParams params = body.getLayoutParams();
        if (params.width != wanted) {
            params.width = wanted;
            body.setLayoutParams(params);
            for (int index = 0; index < columns.size(); index++) {
                Column column = columns.get(index);
                ViewGroup.LayoutParams heading = column.heading.getLayoutParams();
                heading.width = laidWidth(index, width);
                column.heading.setLayoutParams(heading);
            }
        }
        super.onMeasure(widthSpec, heightSpec);
    }

    @Override
    protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
        super.onLayout(changed, left, top, right, bottom);
        int visible = Math.max(1, list.getHeight() / rowHeight + 2);
        if (visible * 4 > ring.length) {
            growRing(visible * 4);
        }
        ask();
    }

    /* ---- The ring of rows ---------------------------------------------- */

    private void growRing(int at) {
        int size = 64;
        while (size < at) {
            size <<= 1;
        }
        Cells[] next = new Cells[size];
        for (int index = 0; index < size; index++) {
            next[index] = new Cells();
        }
        for (Cells cells : ring) {
            if (cells.row >= 0) {
                next[cells.row & (size - 1)] = cells;
            }
        }
        ring = next;
    }

    private Cells slot(int row) {
        Cells cells = ring[row & (ring.length - 1)];
        return cells.row == row ? cells : null;
    }

    /* A row's slot, taken from whatever far row held it; null for a row too far from the screen to keep. */
    private Cells claim(int row) {
        if (row < 0 || row >= rowCount) {
            return null;
        }
        int first = list.getFirstVisiblePosition();
        int centre = first + Math.max(1, list.getChildCount()) / 2;
        if (Math.abs(row - centre) >= ring.length / 2) {
            return null;
        }
        Cells cells = ring[row & (ring.length - 1)];
        if (cells.row != row) {
            cells.reset(row, columns.size());
        }
        return cells;
    }

    /* Asks BTRC for the rows on screen and a screenful ahead, when one of them is missing or stale. */
    private void ask() {
        if (rowCount == 0) {
            return;
        }
        int first = list.getFirstVisiblePosition();
        int count = list.getChildCount();
        if (count == 0) {
            count = Math.max(1, (list.getHeight() > 0 ? list.getHeight() : getHeight()) / rowHeight + 1);
        }
        int from = direction < 0 ? first - count : first;
        int to = direction > 0 ? first + 2 * count : first + count;
        from = Math.max(0, from);
        to = Math.min(rowCount, to);
        if (to <= from) {
            return;
        }
        boolean missing = false;
        for (int row = from; row < to && !missing; row++) {
            Cells cells = slot(row);
            missing = cells == null || cells.stale;
        }
        if (!missing || (from == askedFirst && to - from == askedCount)) {
            return;
        }
        askedFirst = from;
        askedCount = to - from;
        ShimViews.push(ShimViews.TABLE_VISIBLE, control, from, to - from, 0, 0, 0, null);
    }

    private void askSoon() {
        if (!askPosted) {
            askPosted = true;
            postOnAnimation(() -> {
                askPosted = false;
                ask();
            });
        }
    }

    void setRowCount(int rows) {
        if (rows < rowCount) {
            for (Cells cells : ring) {
                if (cells.row >= rows) {
                    cells.reset(-1, columns.size());
                }
            }
        }
        rowCount = Math.max(0, rows);
        if (selection.length() > rowCount) {
            selection.clear(rowCount, selection.length());
            nextSelectedIndex = 0;
            picking &= !selection.isEmpty();
        }
        if (editRow >= rowCount) {
            endEdit(false);
        }
        askedFirst = -1;
        adapter.notifyDataSetChanged();
        askSoon();
    }

    void reloadRows(int first, int count) {
        if (count <= 0) {
            return;
        }
        long end = (long) first + count;
        if (count >= ring.length) {
            /* A full reload only needs to invalidate rows held by the ring. */
            for (Cells cells : ring) {
                if (cells.row >= 0 && cells.row >= first && cells.row < end) {
                    cells.stale = true;
                }
            }
        } else {
            for (int row = Math.max(0, first); row < rowCount && row < end; row++) {
                Cells cells = slot(row);
                if (cells != null) {
                    cells.stale = true;
                }
            }
        }
        askedFirst = -1;
        ask();
    }

    /** One batch of cells and outlines from BTRC: rebinds the rows on screen it changed. */
    void update(int[] cells, byte[] text, int[] ends, boolean[] checked, int[] outlines) {
        int width = columns.size();
        int first = list.getFirstVisiblePosition();
        boolean[] changed = new boolean[list.getChildCount()];
        boolean types = false;
        int start = 0;
        for (int index = 0; index * 2 + 1 < cells.length; index++) {
            int row = cells[index * 2];
            int column = columnIndex(cells[index * 2 + 1]);
            int textEnd = ends[index * 2];
            int symbolEnd = ends[index * 2 + 1];
            Cells slot = column < 0 ? null : claim(row);
            if (slot != null) {
                slot.widen(width);
                String newText = decode(text, start, textEnd, slot.text[column]);
                String newSymbol = decode(text, textEnd, symbolEnd, slot.symbol[column]);
                slot.text[column] = newText;
                slot.symbol[column] = newSymbol.isEmpty() ? null : newSymbol;
                slot.checked[column] = checked[index];
                slot.stale = false;
                if (row >= first && row - first < changed.length) {
                    changed[row - first] = true;
                }
            }
            start = symbolEnd;
        }
        for (int index = 0; index * 4 + 3 < outlines.length; index++) {
            Cells slot = claim(outlines[index * 4]);
            if (slot == null) {
                continue;
            }
            boolean expandable = outlines[index * 4 + 2] != 0;
            types |= slot.expandable != expandable && isOnScreen(slot.row);
            slot.depth = outlines[index * 4 + 1];
            slot.expandable = expandable;
            slot.expanded = outlines[index * 4 + 3] != 0;
            if (slot.row >= first && slot.row - first < changed.length) {
                changed[slot.row - first] = true;
            }
        }
        askedFirst = -1;
        if (types) {
            adapter.notifyDataSetChanged();
            return;
        }
        for (int child = 0; child < changed.length; child++) {
            View view = list.getChildAt(child);
            if (changed[child] && view instanceof RowView) {
                bind((RowView) view, ((RowView) view).row);
            }
        }
    }

    /* The UTF-8 of [from, to) as a string, the one already held when it says the same. */
    private static String decode(byte[] bytes, int from, int to, String held) {
        if (held != null && held.length() == to - from) {
            boolean same = true;
            for (int index = 0; index < held.length() && same; index++) {
                same = held.charAt(index) == (char) (bytes[from + index] & 0xFF) && bytes[from + index] >= 0;
            }
            if (same) {
                return held;
            }
        }
        return new String(bytes, from, to - from, StandardCharsets.UTF_8);
    }

    private boolean isOnScreen(int row) {
        int first = list.getFirstVisiblePosition();
        return row >= first && row < first + list.getChildCount();
    }

    /* ---- Selection ----------------------------------------------------- */

    void setSelection(int first, int count, boolean extend) {
        if (!extend) {
            selection.clear();
        }
        if (count > 0 && first >= 0 && first < rowCount) {
            selection.set(first, first + Math.min(count, rowCount - first));
        }
        picking &= !selection.isEmpty();
        refreshSelection();
    }

    int selectedCount() {
        return selection.cardinality();
    }

    int selected(int index) {
        if (index < 0) {
            return -1;
        }
        // selectedRows() walks forward. A mutation or an earlier index starts a new scan.
        if (nextSelectedIndex == 0 || index < nextSelectedIndex) {
            nextSelectedRow = 0;
            nextSelectedIndex = 0;
        }
        while (nextSelectedIndex <= index) {
            int row = selection.nextSetBit(nextSelectedRow);
            if (row < 0) {
                return -1;
            }
            nextSelectedRow = row + 1;
            nextSelectedIndex++;
        }
        return nextSelectedRow - 1;
    }

    void scrollToRow(int row) {
        if (row < 0 || row >= rowCount || isOnScreen(row) && list.getChildAt(row - list.getFirstVisiblePosition()).getBottom() <= list.getHeight()) {
            return;
        }
        int first = list.getFirstVisiblePosition();
        list.setSelectionFromTop(row, row > first ? Math.max(0, list.getHeight() - rowHeight) : 0);
    }

    void setSort(int column, boolean up) {
        sortColumn = column;
        ascending = up;
        for (Column each : columns) {
            Drawable arrow = each.id == column ? ShimViews.symbol(up ? "chevron-up" : "chevron-down", 18.0) : null;
            each.heading.setCompoundDrawablesRelativeWithIntrinsicBounds(null, null, arrow, null);
        }
    }

    private void refreshSelection() {
        nextSelectedIndex = 0;
        for (int child = 0; child < list.getChildCount(); child++) {
            View view = list.getChildAt(child);
            if (view instanceof RowView) {
                showSelection((RowView) view);
            }
        }
    }

    private void showSelection(RowView view) {
        boolean chosen = view.row >= 0 && selection.get(view.row);
        if (view.isActivated() != chosen) {
            view.setActivated(chosen);
        }
    }

    private int columnAt(float x) {
        float at = x;
        int available = scroller.getWidth();
        for (int index = 0; index < columns.size(); index++) {
            int width = laidWidth(index, available);
            if (at < width) {
                return index;
            }
            at -= width;
        }
        return columns.size() - 1;
    }

    /* A tap: on an editable cell of the selected row, edits it; otherwise selects the row alone and activates it. */
    private void clicked(int row) {
        if (picking) {
            selection.flip(row);
            picking = !selection.isEmpty();
            refreshSelection();
            ShimViews.push(ShimViews.TABLE_SELECTION, control, 0, 0, 0, 0, 0, null);
            return;
        }
        int column = columnAt(pressX);
        boolean only = selection.cardinality() == 1 && selection.get(row);
        if (only && column >= 0 && (columns.get(column).flags & EDITABLE) != 0) {
            beginEdit(row, column);
            return;
        }
        if (!only) {
            selection.clear();
            selection.set(row);
            refreshSelection();
            ShimViews.push(ShimViews.TABLE_SELECTION, control, 0, 0, 0, 0, 0, null);
        }
        ShimViews.push(ShimViews.TABLE_ACTIVATED, control, row, 0, 0, 0, 0, null);
    }

    /* A long press starts picking several rows, as Android lists do: each tap then adds or removes one. */
    private boolean pick(int row) {
        picking = true;
        selection.flip(row);
        picking = !selection.isEmpty();
        refreshSelection();
        ShimViews.push(ShimViews.TABLE_SELECTION, control, 0, 0, 0, 0, 0, null);
        list.performHapticFeedback(android.view.HapticFeedbackConstants.LONG_PRESS);
        return true;
    }

    /* ---- Editing ------------------------------------------------------- */

    private void beginEdit(int row, int column) {
        endEdit(true);
        if (!isOnScreen(row)) {
            return;
        }
        View rowView = list.getChildAt(row - list.getFirstVisiblePosition());
        if (editor == null) {
            editor = new EditText(getContext());
            editor.setSingleLine(true);
            editor.setImeOptions(EditorInfo.IME_ACTION_DONE);
            editor.setBackgroundColor(ShimViews.color(android.R.attr.colorBackgroundFloating, ShimViews.surface()));
            editor.setPaddingRelative(Shim.pixels(16), 0, Shim.pixels(16), 0);
            editor.setOnEditorActionListener((view, action, event) -> {
                endEdit(true);
                return true;
            });
            editor.setOnKeyListener((view, code, event) -> {
                if (code == KeyEvent.KEYCODE_ESCAPE && event.getAction() == KeyEvent.ACTION_DOWN) {
                    endEdit(false);
                    return true;
                }
                return false;
            });
            editor.setOnFocusChangeListener((view, focused) -> {
                if (!focused) {
                    endEdit(true);
                }
            });
        }
        int x = 0;
        for (int index = 0; index < column; index++) {
            x += laidWidth(index, scroller.getWidth());
        }
        Cells cells = slot(row);
        editRow = row;
        editColumn = column;
        editor.setText(cells == null || cells.text[column] == null ? "" : cells.text[column]);
        editor.selectAll();
        FrameLayout.LayoutParams where = new FrameLayout.LayoutParams(laidWidth(column, scroller.getWidth()), rowView.getHeight());
        where.leftMargin = x - scroller.getScrollX();
        where.topMargin = body.getTop() + list.getTop() + rowView.getTop();
        if (editor.getParent() == null) {
            addView(editor, where);
        } else {
            editor.setLayoutParams(where);
        }
        editor.requestFocus();
        InputMethodManager input = (InputMethodManager) getContext().getSystemService(Context.INPUT_METHOD_SERVICE);
        if (input != null) {
            input.showSoftInput(editor, 0);
        }
    }

    private void endEdit(boolean keep) {
        if (editor == null || editRow < 0) {
            return;
        }
        int row = editRow;
        int column = editColumn;
        editRow = -1;
        editColumn = -1;
        String text = editor.getText().toString();
        InputMethodManager input = (InputMethodManager) getContext().getSystemService(Context.INPUT_METHOD_SERVICE);
        if (input != null) {
            input.hideSoftInputFromWindow(editor.getWindowToken(), 0);
        }
        removeView(editor);
        if (keep) {
            ShimViews.push(ShimViews.TABLE_EDITED, control, row, columns.get(column).id, 0, 0, 0, text);
        }
    }

    /* ---- Rows ---------------------------------------------------------- */

    private final class Rows extends BaseAdapter {
        @Override
        public int getCount() {
            return rowCount;
        }

        @Override
        public Object getItem(int row) {
            return null;
        }

        @Override
        public long getItemId(int row) {
            return row;
        }

        @Override
        public boolean hasStableIds() {
            return true;
        }

        @Override
        public int getViewTypeCount() {
            return outline ? 2 : 1;
        }

        @Override
        public int getItemViewType(int row) {
            if (!outline) {
                return 0;
            }
            Cells cells = slot(row);
            return cells != null && cells.expandable ? 1 : 0;
        }

        @Override
        public View getView(int row, View recycled, ViewGroup parent) {
            RowView view = recycled instanceof RowView ? (RowView) recycled : new RowView(parent.getContext(), getItemViewType(row) == 1);
            bind(view, row);
            return view;
        }
    }

    /* Binds `view` to `row`, setting only what differs from what it shows. */
    private void bind(RowView view, int row) {
        binds++;
        view.row = row;
        if (view.version != version) {
            view.rebuild();
        }
        Cells cells = slot(row);
        if (cells == null || cells.stale) {
            askSoon();
        }
        for (int index = 0; index < columns.size(); index++) {
            boolean check = (columns.get(index).flags & CHECK_BOX) != 0;
            String text = cells == null || index >= cells.text.length || cells.text[index] == null ? "" : cells.text[index];
            String symbol = cells == null || index >= cells.symbol.length ? null : cells.symbol[index];
            boolean checked = cells != null && index < cells.checked.length && cells.checked[index];
            view.setCell(index, check, text, symbol, checked);
        }
        if (outline) {
            view.setOutline(cells == null ? 0 : cells.depth, cells != null && cells.expandable, cells != null && cells.expanded);
        }
        showSelection(view);
    }

    /**
     * A row: one fixed-size view per column, laid out by hand. A text cell is
     * a TextView with an optional symbol; a check box cell is a CheckBox. An
     * outline row also has an expander before its first cell.
     */
    final class RowView extends ViewGroup {
        int row = -1;
        int version = -1;
        final boolean branch;
        private View[] cells = new View[0];
        private String[] texts = new String[0];
        private String[] symbols = new String[0];
        private boolean[] checks = new boolean[0];
        private ImageView expander;
        private int depth = -1;
        private boolean expanded;

        RowView(Context context, boolean branch) {
            super(context);
            this.branch = branch;
            rowViewsMade++;
            StateListDrawable background = new StateListDrawable();
            int accent = ShimViews.color(android.R.attr.colorControlActivated, 0xFF6750A4);
            background.addState(new int[] {android.R.attr.state_activated}, new ColorDrawable((accent & 0x00FFFFFF) | 0x29000000));
            background.addState(new int[] {}, new ColorDrawable(0));
            setBackground(background);
            if (branch) {
                expander = new ImageView(context);
                expander.setImageDrawable(ShimViews.symbol("chevron-right", 20.0));
                expander.setScaleType(ImageView.ScaleType.CENTER);
                expander.setBackground(ShimViews.drawable(android.R.attr.selectableItemBackgroundBorderless));
                expander.setFocusable(false);
                expander.setOnClickListener(tapped -> ShimViews.push(ShimViews.TABLE_EXPANDED, control, row, expanded ? 0 : 1, 0, 0, 0, null));
                addView(expander);
            }
        }

        void rebuild() {
            for (View cell : cells) {
                removeView(cell);
            }
            int count = columns.size();
            cells = new View[count];
            texts = new String[count];
            symbols = new String[count];
            checks = new boolean[count];
            for (int index = 0; index < count; index++) {
                final int column = index;
                if ((columns.get(index).flags & CHECK_BOX) != 0) {
                    CheckBox box = new CheckBox(getContext());
                    box.setFocusable(false);
                    box.setMinWidth(Shim.pixels(ShimViews.TOUCH_TARGET));
                    box.setMinHeight(Shim.pixels(ShimViews.TOUCH_TARGET));
                    box.setOnClickListener(tapped -> {
                        boolean on = ((CheckBox) tapped).isChecked();
                        checks[column] = on;
                        Cells held = slot(row);
                        if (held != null && column < held.checked.length) {
                            held.checked[column] = on;
                        }
                        ShimViews.push(ShimViews.TABLE_TOGGLED, control, row, columns.get(column).id, 0, 0, on ? 1 : 0, null);
                    });
                    cells[index] = box;
                } else {
                    TextView text = new TextView(getContext());
                    text.setSingleLine(true);
                    text.setEllipsize(TextUtils.TruncateAt.END);
                    text.setGravity(Gravity.CENTER_VERTICAL);
                    text.setTextSize(14);
                    text.setTextColor(ShimViews.textColor());
                    text.setPaddingRelative(Shim.pixels(16), 0, Shim.pixels(16), 0);
                    text.setCompoundDrawablePadding(Shim.pixels(8));
                    cells[index] = text;
                }
                addView(cells[index], new LayoutParams(1, rowHeight));
            }
            version = ShimTable.this.version;
            depth = -1;
        }

        void setCell(int index, boolean check, String text, String symbol, boolean checked) {
            if (index >= cells.length) {
                return;
            }
            if (check) {
                if (checks[index] != checked || texts[index] == null) {
                    checks[index] = checked;
                    texts[index] = "";
                    ((CheckBox) cells[index]).setChecked(checked);
                }
                if (!TextUtils.equals(cells[index].getContentDescription(), text)) {
                    cells[index].setContentDescription(text);
                }
                return;
            }
            TextView view = (TextView) cells[index];
            if (!text.equals(texts[index])) {
                texts[index] = text;
                view.setText(text);
            }
            if (!TextUtils.equals(symbol, symbols[index])) {
                symbols[index] = symbol;
                view.setCompoundDrawablesRelativeWithIntrinsicBounds(ShimViews.symbol(symbol, 20.0), null, null, null);
            }
        }

        /** The text a cell shows, as bound. */
        String boundText(int index) {
            return index < texts.length ? texts[index] : null;
        }

        /** A cell's view. */
        View cell(int index) {
            return index < cells.length ? cells[index] : null;
        }

        void setOutline(int depthNow, boolean expandable, boolean expandedNow) {
            if (depthNow != depth) {
                depth = depthNow;
                requestLayout();
            }
            if (expander != null && expandedNow != expanded) {
                expanded = expandedNow;
                expander.setRotation(expanded ? 90.0f : 0.0f);
                expander.setContentDescription(expanded ? "Collapse" : "Expand");
            }
        }

        private int indent() {
            return outline ? Math.max(0, depth) * Shim.pixels(16) + Shim.pixels(ShimViews.TOUCH_TARGET) : 0;
        }

        @Override
        protected void onMeasure(int widthSpec, int heightSpec) {
            int available = scroller.getWidth();
            int total = 0;
            for (int index = 0; index < cells.length && index < columns.size(); index++) {
                int width = laidWidth(index, available);
                if (index == 0) {
                    width = Math.max(0, width - indent());
                }
                ViewGroup.LayoutParams params = cells[index].getLayoutParams();
                if (params.width != width) {
                    params.width = width;
                }
                cells[index].measure(MeasureSpec.makeMeasureSpec(width, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(rowHeight, MeasureSpec.EXACTLY));
                total += laidWidth(index, available);
            }
            if (expander != null) {
                int side = Shim.pixels(ShimViews.TOUCH_TARGET);
                expander.measure(MeasureSpec.makeMeasureSpec(side, MeasureSpec.EXACTLY), MeasureSpec.makeMeasureSpec(rowHeight, MeasureSpec.EXACTLY));
            }
            setMeasuredDimension(Math.max(total, MeasureSpec.getSize(widthSpec)), rowHeight);
        }

        @Override
        protected void onLayout(boolean changed, int left, int top, int right, int bottom) {
            int x = 0;
            if (outline) {
                int start = Math.max(0, depth) * Shim.pixels(16);
                if (expander != null) {
                    expander.layout(start, 0, start + expander.getMeasuredWidth(), rowHeight);
                }
                x = indent();
            }
            for (View cell : cells) {
                cell.layout(x, 0, x + cell.getMeasuredWidth(), rowHeight);
                x += cell.getMeasuredWidth();
            }
        }

        @Override
        public boolean onInterceptTouchEvent(MotionEvent event) {
            if (event.getActionMasked() == MotionEvent.ACTION_DOWN) {
                pressX = event.getX();
            }
            return false;
        }

        @Override
        public void onInitializeAccessibilityNodeInfo(android.view.accessibility.AccessibilityNodeInfo info) {
            super.onInitializeAccessibilityNodeInfo(info);
            info.setSelected(isActivated());
        }
    }
}
