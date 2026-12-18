/* btrc-native-justification: hardware — Android hands pad keys and joystick motion only to the host activity on the main thread and reports pads only to an InputDeviceListener, so compiled Java has to receive them. */
package dev.btrc.hardware;

import android.content.Context;
import android.hardware.BatteryState;
import android.hardware.input.InputManager;
import android.os.Build;
import android.os.CombinedVibration;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.os.VibratorManager;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;

/**
 * The Java half of Library.Hardware.Gamepad on Android. GamepadProvider.btrc
 * owns the pads: which slot each gets, what a key means, the d-pad from the
 * hat, the trigger switches and when a battery is read. This class receives
 * what only compiled Java can and records it in a bounded queue that the
 * provider drains on the hub's thread.
 *
 * The host activity calls install once and passes every key and joystick
 * event to key and motion. While a hub is open those two queue a pad's
 * events and return true, so the activity does not also act on them: an
 * unhandled B button would otherwise become Back. Neither waits for the
 * provider. The rest are typed framework calls the provider cannot make
 * itself: motion ranges, the vibrators and the battery, which need nested
 * classes or Android 12.
 */
public final class Gamepads implements InputManager.InputDeviceListener {
    /* Record kinds, numbered as GamepadProvider.btrc reads them. */
    private static final int DEVICE = 1;
    private static final int GONE = 2;
    private static final int BUTTON = 3;
    private static final int MOTION = 4;
    private static final int LOST = 5;
    /* Input stops RESERVE records short of CAPACITY, so device changes and
     * the LOST marker still fit when the provider falls behind. */
    private static final int CAPACITY = 1024;
    private static final int RESERVE = 64;
    private static final int INTS = 4;
    private static final int FLOATS = 10;
    private static final int[] ints = new int[CAPACITY * INTS];
    private static final float[] floats = new float[CAPACITY * FLOATS];
    private static final Object queue = new Object();
    private static int head;
    private static int size;
    private static boolean inputLost;
    private static boolean devicesLost;
    private static final Gamepads listener = new Gamepads();
    private static volatile Context context;
    private static volatile int[] keys = new int[0];
    private static volatile boolean watching;

    private Gamepads() {}

    /** Called by the host activity's onCreate. */
    public static void install(Context owner) {
        context = owner.getApplicationContext();
    }

    private static InputManager manager() {
        Context owner = context;
        return owner == null ? null : (InputManager)owner.getSystemService(Context.INPUT_SERVICE);
    }

    /** Starts queueing; keyCodes are Android key codes in GamepadButton order. False before install. */
    public static boolean start(int[] keyCodes) {
        InputManager input = manager();
        if (input == null) return false;
        keys = keyCodes.clone();
        synchronized (queue) {
            head = 0;
            size = 0;
            inputLost = false;
            devicesLost = false;
        }
        input.registerInputDeviceListener(listener, new Handler(Looper.getMainLooper()));
        watching = true;
        return true;
    }

    /** Stops queueing and drops what the provider has not drained. */
    public static void stop() {
        watching = false;
        InputManager input = manager();
        if (input != null) input.unregisterInputDeviceListener(listener);
        synchronized (queue) {
            size = 0;
        }
    }

    /** The ids of every input device Android lists now. */
    public static int[] devices() {
        InputManager input = manager();
        return input == null ? new int[0] : input.getInputDeviceIds();
    }

    /** Moves the oldest records into records, 4 ints each, and values, 10 floats each; returns how many moved. */
    public static int drain(int[] records, float[] values) {
        synchronized (queue) {
            int count = Math.min(size, Math.min(records.length / INTS, values.length / FLOATS));
            for (int n = 0; n < count; n++) {
                int slot = (head + n) % CAPACITY;
                System.arraycopy(ints, slot * INTS, records, n * INTS, INTS);
                System.arraycopy(floats, slot * FLOATS, values, n * FLOATS, FLOATS);
            }
            head = (head + count) % CAPACITY;
            size -= count;
            return count;
        }
    }

    /** Whether records were dropped without a LOST marker since the last call. */
    public static boolean rescan() {
        synchronized (queue) {
            boolean lost = devicesLost;
            devicesLost = false;
            return lost;
        }
    }

    /** Appends one record and returns its slot, or -1 when it was dropped. The caller holds queue. */
    private static int append(int kind, int device, int first, int second) {
        boolean input = kind == BUTTON || kind == MOTION;
        if (input && size >= CAPACITY - RESERVE) {
            if (!inputLost) {
                inputLost = true;
                if (size < CAPACITY) {
                    put(LOST, device, 0, 0);
                } else {
                    devicesLost = true;
                }
            }
            return -1;
        }
        if (size >= CAPACITY) {
            devicesLost = true;
            return -1;
        }
        if (input) inputLost = false;
        return put(kind, device, first, second);
    }

    private static int put(int kind, int device, int first, int second) {
        int slot = (head + size) % CAPACITY;
        size++;
        int at = slot * INTS;
        ints[at] = kind;
        ints[at + 1] = device;
        ints[at + 2] = first;
        ints[at + 3] = second;
        return slot;
    }

    private static void record(int kind, int device, int first, int second) {
        synchronized (queue) {
            append(kind, device, first, second);
        }
    }

    private static boolean isPad(InputDevice device) {
        if (device == null || device.isVirtual()) return false;
        int sources = device.getSources();
        return (sources & InputDevice.SOURCE_GAMEPAD) == InputDevice.SOURCE_GAMEPAD
                || (sources & InputDevice.SOURCE_JOYSTICK) == InputDevice.SOURCE_JOYSTICK;
    }

    /** Whether Android marks the device a gamepad or joystick; key and motion take the same pads. */
    public static boolean pad(int id) {
        return isPad(InputDevice.getDevice(id));
    }

    /** Whether the device reports a joystick motion range for a MotionEvent axis. */
    public static boolean hasAxis(int id, int axis) {
        InputDevice device = InputDevice.getDevice(id);
        return device != null && device.getMotionRange(axis, InputDevice.SOURCE_JOYSTICK) != null;
    }

    /* InputDevice.getVibrator is the only way to a pad's motor before Android 12. */
    /** The vibration motors Android can drive on the device. */
    @SuppressWarnings("deprecation")
    public static int motors(int id) {
        InputDevice device = InputDevice.getDevice(id);
        if (device == null) return 0;
        if (Build.VERSION.SDK_INT >= 31) return Motors.count(device);
        Vibrator vibrator = device.getVibrator();
        return vibrator != null && vibrator.hasVibrator() ? 1 : 0;
    }

    /** Runs the motors; strengths are 1 to 255, or 0 to leave a motor of a pair off. */
    @SuppressWarnings("deprecation")
    public static boolean vibrate(int id, int heavy, int light, int milliseconds) {
        InputDevice device = InputDevice.getDevice(id);
        if (device == null) return false;
        if (Build.VERSION.SDK_INT >= 31) return Motors.run(device, heavy, light, milliseconds);
        Vibrator vibrator = device.getVibrator();
        if (vibrator == null || !vibrator.hasVibrator()) return false;
        vibrator.vibrate(VibrationEffect.createOneShot(milliseconds, heavy));
        return true;
    }

    /** Stops the motors. */
    @SuppressWarnings("deprecation")
    public static boolean cancel(int id) {
        InputDevice device = InputDevice.getDevice(id);
        if (device == null) return false;
        if (Build.VERSION.SDK_INT >= 31) return Motors.cancel(device);
        Vibrator vibrator = device.getVibrator();
        if (vibrator == null || !vibrator.hasVibrator()) return false;
        vibrator.cancel();
        return true;
    }

    /** Fills reading with present (1 or 0), capacity (0 to 1, or NaN) and the BatteryManager status; false before Android 12. */
    public static boolean battery(int id, float[] reading) {
        InputDevice device = InputDevice.getDevice(id);
        if (device == null || Build.VERSION.SDK_INT < 31) return false;
        Motors.battery(device, reading);
        return true;
    }

    @Override
    public void onInputDeviceAdded(int id) {
        if (watching) record(DEVICE, id, 0, 0);
    }

    @Override
    public void onInputDeviceRemoved(int id) {
        if (watching) record(GONE, id, 0, 0);
    }

    /* A device can gain its joystick source after it is added. */
    @Override
    public void onInputDeviceChanged(int id) {
        if (watching) record(DEVICE, id, 0, 0);
    }

    private static int button(int keyCode) {
        int[] table = keys;
        for (int index = 0; index < table.length; index++) {
            if (table[index] == keyCode) return index;
        }
        return -1;
    }

    /** Takes a key event from the host activity; true when it was a pad's button and a hub is open. */
    public static boolean key(KeyEvent event) {
        if (!watching || !isPad(event.getDevice())) return false;
        int button = button(event.getKeyCode());
        if (button < 0) return false;
        if (event.getAction() == KeyEvent.ACTION_DOWN) {
            if (event.getRepeatCount() == 0) record(BUTTON, event.getDeviceId(), button, 1);
        } else if (event.getAction() == KeyEvent.ACTION_UP) {
            record(BUTTON, event.getDeviceId(), button, 0);
        }
        return true;
    }

    private static float centred(MotionEvent event, InputDevice device, int axis) {
        InputDevice.MotionRange range = device.getMotionRange(axis, event.getSource());
        float value = event.getAxisValue(axis);
        return range == null || Math.abs(value) <= range.getFlat() ? 0 : value;
    }

    /** Takes a generic motion event from the host activity; true when it was a pad's sticks and a hub is open. */
    public static boolean motion(MotionEvent event) {
        if (!watching || event.getAction() != MotionEvent.ACTION_MOVE
                || (event.getSource() & InputDevice.SOURCE_JOYSTICK) != InputDevice.SOURCE_JOYSTICK) return false;
        InputDevice device = event.getDevice();
        if (!isPad(device)) return false;
        /* The sticks with the dead zone applied, then the raw trigger, brake, gas and hat values. */
        float leftX = centred(event, device, MotionEvent.AXIS_X);
        float leftY = centred(event, device, MotionEvent.AXIS_Y);
        float rightX = centred(event, device, MotionEvent.AXIS_Z);
        float rightY = centred(event, device, MotionEvent.AXIS_RZ);
        float leftTrigger = event.getAxisValue(MotionEvent.AXIS_LTRIGGER);
        float brake = event.getAxisValue(MotionEvent.AXIS_BRAKE);
        float rightTrigger = event.getAxisValue(MotionEvent.AXIS_RTRIGGER);
        float gas = event.getAxisValue(MotionEvent.AXIS_GAS);
        float hatX = event.getAxisValue(MotionEvent.AXIS_HAT_X);
        float hatY = event.getAxisValue(MotionEvent.AXIS_HAT_Y);
        synchronized (queue) {
            int slot = append(MOTION, event.getDeviceId(), 0, 0);
            if (slot >= 0) {
                int at = slot * FLOATS;
                floats[at] = leftX;
                floats[at + 1] = leftY;
                floats[at + 2] = rightX;
                floats[at + 3] = rightY;
                floats[at + 4] = leftTrigger;
                floats[at + 5] = brake;
                floats[at + 6] = rightTrigger;
                floats[at + 7] = gas;
                floats[at + 8] = hatX;
                floats[at + 9] = hatY;
            }
        }
        return true;
    }

    /* What needs Android 12, kept in a class of its own so older systems never load it. */
    private static final class Motors {
        static int count(InputDevice device) {
            return device.getVibratorManager().getVibratorIds().length;
        }

        static boolean cancel(InputDevice device) {
            VibratorManager motors = device.getVibratorManager();
            if (motors.getVibratorIds().length == 0) return false;
            motors.cancel();
            return true;
        }

        static boolean run(InputDevice device, int heavy, int light, int milliseconds) {
            VibratorManager motors = device.getVibratorManager();
            int[] ids = motors.getVibratorIds();
            if (ids.length == 0) return false;
            if (ids.length >= 2) {
                /* A pad with two motors lists the heavy one first. */
                CombinedVibration.ParallelCombination both = CombinedVibration.startParallel();
                if (heavy > 0) both.addVibrator(ids[0], VibrationEffect.createOneShot(milliseconds, heavy));
                if (light > 0) both.addVibrator(ids[1], VibrationEffect.createOneShot(milliseconds, light));
                motors.vibrate(both.combine());
            } else {
                motors.vibrate(CombinedVibration.createParallel(VibrationEffect.createOneShot(milliseconds, heavy)));
            }
            return true;
        }

        static void battery(InputDevice device, float[] reading) {
            BatteryState state = device.getBatteryState();
            reading[0] = state.isPresent() ? 1 : 0;
            reading[1] = state.getCapacity();
            reading[2] = state.getStatus();
        }
    }
}
