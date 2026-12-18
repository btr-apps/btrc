/* btrc-native-justification: abi — Android requires views, listeners and the activity as compiled Java subclasses; the Java projection cannot implement listener interfaces, subclass framework classes, name nested classes or upcast a widget to View, so the shim's view work stays here until it can (btrc#420). */
package dev.btrc.shim;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.BitmapDrawable;
import android.hardware.HardwareBuffer;
import android.widget.ImageView;

/** Display the producer's buffer directly. A software snapshot takes its own copy. */
final class SharedFrameImage extends ImageView {
    SharedFrameImage(Context context) {
        super(context);
        setScaleType(ScaleType.FIT_CENTER);
    }

    boolean present(HardwareBuffer buffer) {
        Bitmap image = Bitmap.wrapHardwareBuffer(buffer, null);
        if (image == null) { return false; }
        setImageBitmap(image);
        invalidate();
        return true;
    }

    @Override
    protected void onDraw(Canvas canvas) {
        if (canvas.isHardwareAccelerated() || !(getDrawable() instanceof BitmapDrawable)) {
            super.onDraw(canvas);
            return;
        }
        BitmapDrawable source = (BitmapDrawable) getDrawable();
        Bitmap copy = source.getBitmap().copy(Bitmap.Config.ARGB_8888, false);
        if (copy == null) { return; }
        int saved = canvas.save();
        try {
            canvas.translate(getPaddingLeft(), getPaddingTop());
            canvas.concat(getImageMatrix());
            canvas.drawBitmap(copy, null, source.getBounds(), source.getPaint());
        } finally {
            canvas.restoreToCount(saved);
            copy.recycle();
        }
    }
}
