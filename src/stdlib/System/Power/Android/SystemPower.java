package dev.btrc.power;

import android.Manifest;
import android.app.Activity;
import android.app.Application;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.view.WindowManager;

import java.util.ArrayList;
import java.util.HashMap;

/** btrc-native-justification: abi — a BroadcastReceiver and an ActivityLifecycleCallbacks must be compiled
 * Java subclasses, and PowerManager.WakeLock, Window flags and Build.VERSION are nested classes the Java
 * projection cannot reach yet.
 *
 * The Java half of Library.System.Power on Android; Android/PowerProvider.btrc makes every decision. This
 * class holds the Context the host activity installs, keeps the screen-on flag on the activities' windows,
 * holds partial wake locks by number, and records the power broadcasts in a log of the newest 64 that each
 * btrc monitor reads with its own cursor. */
public final class SystemPower {
    private static final int LOG_SIZE = 64;
    private static final Object state = new Object();
    private static final Handler main = new Handler(Looper.getMainLooper());
    private static final ArrayList<Activity> activities = new ArrayList<>();
    private static final HashMap<Integer, PowerManager.WakeLock> locks = new HashMap<>();
    private static final Receiver receiver = new Receiver();
    /* Each record: the broadcast (0 battery, 1 screen off, 2 screen on, 3 unplugged, 4 plugged), then a
     * battery broadcast's EXTRA_LEVEL, EXTRA_SCALE and EXTRA_PRESENT (1 or 0). */
    private static final int[] log = new int[LOG_SIZE * 4];
    private static long logged;
    private static Context application;
    private static int screenHolders;
    private static int watchers;
    private static int nextLock = 1;

    private SystemPower() {}

    /** Call from the host's activity, on the main thread. */
    public static void install(Context context) {
        synchronized (state) {
            if (application == null) {
                Context whole = context.getApplicationContext();
                application = whole != null ? whole : context;
                if (application instanceof Application) {
                    ((Application) application).registerActivityLifecycleCallbacks(new Activities());
                }
            }
            /* An activity that installs from its own onCreate was created before the callbacks were registered. */
            if (context instanceof Activity && !activities.contains(context)) {
                activities.add((Activity) context);
            }
        }
    }

    /** The application Context; null until the activity installs this class. */
    public static Context context() {
        synchronized (state) {
            return application;
        }
    }

    /* --- The display --- */

    /** Whether there is an activity whose window can keep the screen on. */
    public static boolean canHoldScreen() {
        synchronized (state) {
            return application != null && !activities.isEmpty();
        }
    }

    public static boolean holdScreen() {
        synchronized (state) {
            if (application == null || activities.isEmpty()) {
                return false;
            }
            screenHolders++;
        }
        main.post(SystemPower::applyScreen);
        return true;
    }

    public static void dropScreen() {
        synchronized (state) {
            if (screenHolders <= 0) {
                return;
            }
            screenHolders--;
        }
        main.post(SystemPower::applyScreen);
    }

    /* Main thread: a window's flags belong to it. */
    private static void applyScreen() {
        boolean on;
        Activity[] all;
        synchronized (state) {
            on = screenHolders > 0;
            all = activities.toArray(new Activity[0]);
        }
        for (Activity activity : all) {
            applyScreen(activity, on);
        }
    }

    private static void applyScreen(Activity activity, boolean on) {
        if (on) {
            activity.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else {
            activity.getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        }
    }

    /* An activity made while a lock is held, such as after a rotation, keeps the screen on too. */
    private static final class Activities implements Application.ActivityLifecycleCallbacks {
        @Override
        public void onActivityCreated(Activity activity, Bundle saved) {
            boolean on;
            synchronized (state) {
                if (!activities.contains(activity)) {
                    activities.add(activity);
                }
                on = screenHolders > 0;
            }
            if (on) {
                applyScreen(activity, true);
            }
        }

        @Override
        public void onActivityDestroyed(Activity activity) {
            synchronized (state) {
                activities.remove(activity);
            }
        }

        @Override
        public void onActivityStarted(Activity activity) {}

        @Override
        public void onActivityResumed(Activity activity) {}

        @Override
        public void onActivityPaused(Activity activity) {}

        @Override
        public void onActivityStopped(Activity activity) {}

        @Override
        public void onActivitySaveInstanceState(Activity activity, Bundle saved) {}
    }

    /* --- The system --- */

    /** Takes a partial wake lock tagged `tag`. Returns its number, above 0, or 0 when the app's
     * manifest lacks WAKE_LOCK or PowerManager has none; a refusal of PowerManager's own throws. */
    public static int holdSystem(String tag) {
        Context context = context();
        if (context == null || context.checkSelfPermission(Manifest.permission.WAKE_LOCK) != PackageManager.PERMISSION_GRANTED) {
            return 0;
        }
        PowerManager manager = (PowerManager) context.getSystemService(Context.POWER_SERVICE);
        PowerManager.WakeLock lock = manager == null ? null : manager.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, tag);
        if (lock == null) {
            return 0;
        }
        lock.setReferenceCounted(false);
        lock.acquire();
        synchronized (state) {
            int number = nextLock++;
            locks.put(number, lock);
            return number;
        }
    }

    public static void dropSystem(int number) {
        PowerManager.WakeLock lock;
        synchronized (state) {
            lock = locks.remove(number);
        }
        if (lock != null && lock.isHeld()) {
            lock.release();
        }
    }

    /* --- Events --- */

    /** Starts the receiver for the first monitor. False when nothing is installed. */
    public static boolean watch() {
        synchronized (state) {
            if (application == null) {
                return false;
            }
            watchers++;
            if (watchers > 1) {
                return true;
            }
            IntentFilter filter = new IntentFilter();
            filter.addAction(Intent.ACTION_BATTERY_CHANGED);
            filter.addAction(Intent.ACTION_POWER_CONNECTED);
            filter.addAction(Intent.ACTION_POWER_DISCONNECTED);
            filter.addAction(Intent.ACTION_SCREEN_ON);
            filter.addAction(Intent.ACTION_SCREEN_OFF);
            /* The system's own broadcasts reach a receiver that is not exported. */
            if (Build.VERSION.SDK_INT >= 33) {
                application.registerReceiver(receiver, filter, Context.RECEIVER_NOT_EXPORTED);
            } else {
                application.registerReceiver(receiver, filter);
            }
            return true;
        }
    }

    /** Stops the receiver with the last monitor. */
    public static void unwatch() {
        synchronized (state) {
            if (watchers <= 0) {
                return;
            }
            watchers--;
            if (watchers == 0) {
                application.unregisterReceiver(receiver);
            }
        }
    }

    /** The cursor of the next broadcast to be recorded. */
    public static long position() {
        synchronized (state) {
            return logged;
        }
    }

    /** Copies the first recorded broadcast at or after `cursor` into `record` (4 ints). Returns the
     * cursor after it, or `cursor` when there is none; a cursor older than the log starts at its
     * oldest record. */
    public static long read(long cursor, int[] record) {
        synchronized (state) {
            long first = Math.max(cursor, logged - LOG_SIZE);
            if (first >= logged) {
                return cursor;
            }
            System.arraycopy(log, (int) (first % LOG_SIZE) * 4, record, 0, 4);
            return first + 1;
        }
    }

    private static void record(int broadcast, Intent intent) {
        synchronized (state) {
            int at = (int) (logged % LOG_SIZE) * 4;
            log[at] = broadcast;
            log[at + 1] = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
            log[at + 2] = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
            log[at + 3] = intent.getBooleanExtra(BatteryManager.EXTRA_PRESENT, true) ? 1 : 0;
            logged++;
        }
    }

    private static final class Receiver extends BroadcastReceiver {
        @Override
        public void onReceive(Context context, Intent intent) {
            String action = intent.getAction();
            if (Intent.ACTION_BATTERY_CHANGED.equals(action)) {
                record(0, intent);
            } else if (Intent.ACTION_SCREEN_OFF.equals(action)) {
                record(1, intent);
            } else if (Intent.ACTION_SCREEN_ON.equals(action)) {
                record(2, intent);
            } else if (Intent.ACTION_POWER_DISCONNECTED.equals(action)) {
                record(3, intent);
            } else if (Intent.ACTION_POWER_CONNECTED.equals(action)) {
                record(4, intent);
            }
        }
    }
}
