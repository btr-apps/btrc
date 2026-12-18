package dev.btrc.theme;

import android.content.Context;
import android.content.res.Configuration;
import android.view.accessibility.AccessibilityManager;
import java.lang.reflect.Method;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.Consumer;

/**
 * The Java half of Library.UI.Theme's appearance monitor on Android. The provider
 * (AppearanceProvider.btrc) reads the configuration and the accent itself through
 * the Java projection; this class exists for what btrc cannot do there: hold the
 * Context the host activity installs, count configuration changes the activity
 * passes on, implement the high-contrast listener and call the hidden accessibility
 * methods by reflection. The activity must declare uiMode in android:configChanges,
 * or Android restarts it for a night-mode switch instead of reporting one.
 */
public final class Appearance {
    private static final AtomicInteger changes = new AtomicInteger();
    private static volatile Context context;
    private static Consumer<Boolean> contrastListener;

    private Appearance() {
    }

    /** Called by the host activity's onCreate, on the main thread. */
    public static void install(Context owner) {
        context = owner.getApplicationContext();
        watchContrast();
    }

    /** Called by the activity's onConfigurationChanged. */
    public static void configurationChanged(Configuration changed) {
        changes.incrementAndGet();
    }

    /** The application Context, or null before the activity installs this class. */
    public static Context context() {
        return context;
    }

    /** The number of configuration changes and high-contrast text notices so far. */
    public static int changes() {
        return changes.get();
    }

    /** High-contrast text is on: public from Android 16, a hidden method before it. */
    public static boolean highContrast() {
        AccessibilityManager manager = accessibility();
        if (manager == null) return false;
        for (String name : new String[] {"isHighContrastTextEnabled", "isHighTextContrastEnabled"}) {
            try {
                Method method = AccessibilityManager.class.getMethod(name);
                return Boolean.TRUE.equals(method.invoke(manager));
            } catch (ReflectiveOperationException | RuntimeException absent) {
                // Try the older name; a device with neither reports none.
            }
        }
        return false;
    }

    private static AccessibilityManager accessibility() {
        Context owner = context;
        return owner == null ? null : (AccessibilityManager)owner.getSystemService(Context.ACCESSIBILITY_SERVICE);
    }

    /** Android 16 tells listeners when high-contrast text changes; older systems say nothing. */
    private static synchronized void watchContrast() {
        AccessibilityManager manager = accessibility();
        Context owner = context;
        if (manager == null || owner == null || contrastListener != null) return;
        Consumer<Boolean> listener = new Consumer<Boolean>() {
            @Override
            public void accept(Boolean enabled) {
                changes.incrementAndGet();
            }
        };
        try {
            Method add = AccessibilityManager.class.getMethod(
                    "addHighContrastTextStateChangeListener", Executor.class, Consumer.class);
            add.invoke(manager, owner.getMainExecutor(), listener);
            contrastListener = listener;
        } catch (ReflectiveOperationException | RuntimeException absent) {
            // Before Android 16 a change is seen with the next reading.
        }
    }
}
