package dev.btrc.shim;

import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.Rect;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;
import android.view.PixelCopy;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

/** Only the directory case uses this host. The system launches the real picker. */
public final class PickerActivity extends ShimActivity implements SurfaceHolder.Callback {
    private final CountDownLatch resumed = new CountDownLatch(1);
    private int pending = -1;
    private boolean covered;
    private boolean sent;
    private boolean cancelled;
    private Shim.Window window;
    private SurfaceView view;
    private SurfaceHolder original;
    private int generation;
    private int created;
    private int destroyed;
    private boolean copying;
    private int observed;

    private void record(String state) {
        Log.i("btrc-probe", getPackageName() + " picker " + getIntent().getStringExtra("pickerRun") + " " + state);
    }

    private void trace(String detail) {
        Log.i("btrc-probe", getPackageName() + " surface " + getIntent().getStringExtra("pickerRun") + " " + detail
                + " owner=" + (window == null ? -1 : window.id) + " sameWindow=" + sameWindow()
                + " created=" + created + " destroyed=" + destroyed
                + " generation=" + (window == null ? -1 : window.surfaceGeneration)
                + " shim=" + (window != null && valid(window.surface))
                + " holder=" + (original != null && valid(original.getSurface()))
                + " visibility=" + (view == null ? -1 : view.getWindowVisibility()));
    }

    private static boolean valid(Surface surface) { return surface != null && surface.isValid(); }

    private boolean sameWindow() {
        return window != null && Shim.topWindow() == window && Shim.screenWindow() == window
                && view != null && window.content == view && view.isAttachedToWindow() && view.getHolder() == original;
    }

    private boolean ready() {
        return sameWindow() && created == destroyed && created <= 1
                && window.surfaceGeneration == generation + created && generation > 0
                && valid(window.surface) && valid(original.getSurface())
                && view.getWindowVisibility() == View.VISIBLE && !original.getSurfaceFrame().isEmpty();
    }

    /** Read the SurfaceView's queue, independent of the native panel above it.
     * The caller continues serving frames until the copy reaches the new clear. */
    public static boolean frame(int phase) {
        return Shim.onUi(() -> {
            ShimActivity host = Shim.activity();
            if (!(host instanceof PickerActivity)) { return false; }
            return ((PickerActivity)host).checkFrame(phase);
        });
    }

    private boolean checkFrame(int phase) {
        if (observed == phase) { return true; }
        if (copying || isFinishing() || isDestroyed() || observed + 1 != phase) { return false; }
        if (phase == 1 && window == null) {
            Shim.Window owner = Shim.topWindow();
            if (owner == null || !(owner.content instanceof SurfaceView) || !valid(owner.surface)) { return false; }
            window = owner;
            view = (SurfaceView)owner.content;
            original = view.getHolder();
            generation = owner.surfaceGeneration;
            original.addCallback(this);
            trace("before");
        }
        if (phase == 2 && (!cancelled || resumed.getCount() != 0)) { return false; }
        if (!ready()) { return false; }
        int sampled = window.surfaceGeneration;
        Rect bounds = original.getSurfaceFrame();
        int x = bounds.centerX();
        int y = bounds.centerY();
        Bitmap pixel = Bitmap.createBitmap(1, 1, Bitmap.Config.ARGB_8888);
        copying = true;
        PixelCopy.request(view, new Rect(x, y, x + 1, y + 1), pixel, result -> {
            copying = false;
            int color = pixel.getPixel(0, 0);
            pixel.recycle();
            if (result != PixelCopy.SUCCESS || !ready() || sampled != window.surfaceGeneration) { return; }
            int low = Math.min(Color.red(color), Math.min(Color.green(color), Color.blue(color)));
            int high = Math.max(Color.red(color), Math.max(Color.green(color), Color.blue(color)));
            // Linear and sRGB swapchains can encode the dark clear differently.
            if (Color.alpha(color) < 247 || high - low > 12) { return; }
            if (phase == 1 ? low < 220 : low < 16 || high > 112) { return; }
            trace("phase=" + phase + " pixel=" + Integer.toHexString(color));
            if (phase == 2) {
                record(created == 0 ? "retained" : "replaced");
                original.removeCallback(this);
            }
            record(phase == 1 ? "light" : "dark");
            observed = phase;
        }, new Handler(Looper.getMainLooper()));
        return false;
    }

    @Override
    @SuppressWarnings("deprecation")
    public void startActivityForResult(Intent intent, int request) {
        if (Intent.ACTION_OPEN_DOCUMENT_TREE.equals(intent.getAction())) {
            if (pending != -1 || sent || request < 0 || observed != 1 || created != 0 || !ready()) {
                throw new IllegalStateException("unexpected folder request or surface change before launch");
            }
            pending = request;
            record("requested");
            trace("launch");
        }
        super.startActivityForResult(intent, request);
    }

    @Override public void surfaceCreated(SurfaceHolder holder) { created++; trace("surfaceCreated"); }
    @Override public void surfaceDestroyed(SurfaceHolder holder) { destroyed++; trace("surfaceDestroyed"); }
    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) { trace("surfaceChanged"); }

    @Override
    protected void onStop() {
        super.onStop();
        if (pending != -1) { covered = true; trace("stop"); }
    }

    /** Answer.done joins this worker before changing the window's appearance. */
    public static boolean cancelFolder() {
        PickerActivity requested = Shim.onUi(() -> {
            ShimActivity host = Shim.activity();
            if (!(host instanceof PickerActivity)) { return null; }
            PickerActivity owner = (PickerActivity)host;
            if (!owner.covered || owner.pending == -1 || owner.sent || owner.hasWindowFocus()) { return null; }
            if (owner.isFinishing() || owner.isDestroyed()) { return null; }
            owner.trace("beforeFinish");
            boolean kept = owner.destroyed == 0 && valid(owner.window.surface) && valid(owner.original.getSurface());
            boolean lost = owner.destroyed == 1 && owner.window.surface == null && !valid(owner.original.getSurface());
            boolean expected = owner.sameWindow() && owner.created == 0 && (kept || lost);
            owner.record(expected ? "covered" : "unexpected covered surface");
            owner.sent = true;
            owner.finishActivity(owner.pending);
            return owner;
        });
        if (requested == null) { return false; }
        try {
            return requested.resumed.await(10, TimeUnit.SECONDS);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    @Override
    @SuppressWarnings("deprecation")
    protected void onActivityResult(int request, int result, Intent data) {
        if (pending != -1 && request == pending) {
            cancelled = sent && result == RESULT_CANCELED;
            pending = -1;
            record(cancelled ? "cancelled" : "unexpected result");
            trace("result");
        }
        super.onActivityResult(request, result, data);
    }

    @Override
    protected void onResume() {
        super.onResume();
        covered = false;
        if (cancelled) {
            trace("resume");
            record("resumed");
            resumed.countDown();
        }
    }

    @Override
    protected void onDestroy() {
        if (original != null) { original.removeCallback(this); }
        record(isFinishing() ? "closed" : "destroyed unexpectedly");
        super.onDestroy();
    }
}
