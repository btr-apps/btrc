/* btrc-native-justification: hardware — BluetoothManager comes from Context.getSystemService, and android.bluetooth.BluetoothAdapter shares its simple name with the stdlib's BluetoothAdapter, so btrc reaches the adapter only through these typed calls. */
package dev.btrc.hardware;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothManager;
import android.content.Context;
import android.content.pm.PackageManager;

/**
 * The application's Bluetooth adapter for Library.Hardware.Bluetooth
 * (Android/BluetoothAdapterProvider.btrc), which decides what each property
 * means. Android owns power and pairing UI; runtime Bluetooth permissions
 * belong to the host app. Every call but present throws
 * IllegalStateException when the device has no adapter.
 */
public final class BluetoothRadio {
    private static volatile Context context;

    private BluetoothRadio() {}

    /** Called by the host activity's onCreate. */
    public static void install(Context owner) {
        context = owner.getApplicationContext();
        BluetoothLE.install();
    }

    static BluetoothAdapter adapter() {
        Context owner = context;
        if (owner == null) return null;
        BluetoothManager manager = (BluetoothManager)owner.getSystemService(Context.BLUETOOTH_SERVICE);
        return manager == null ? null : manager.getAdapter();
    }

    private static BluetoothAdapter radio() {
        BluetoothAdapter adapter = adapter();
        if (adapter == null) throw new IllegalStateException("no Bluetooth adapter");
        return adapter;
    }

    /** Whether the device has an adapter the app can reach. */
    public static boolean present() {
        return adapter() != null;
    }

    /** BluetoothAdapter.getName. */
    public static String name() {
        return radio().getName();
    }

    /** BluetoothAdapter.getAddress; throws SecurityException without LOCAL_MAC_ADDRESS. */
    public static String address() {
        return radio().getAddress();
    }

    /** BluetoothAdapter.isEnabled. */
    public static boolean enabled() {
        return radio().isEnabled();
    }

    /** BluetoothAdapter.getScanMode. */
    public static int scanMode() {
        return radio().getScanMode();
    }

    /** BluetoothAdapter.setName. */
    public static boolean rename(String name) {
        return radio().setName(name);
    }

    /** The bond state of the remote device at address. */
    public static int bondState(String address) {
        return radio().getRemoteDevice(address).getBondState();
    }

    static boolean lowEnergyAvailable() {
        Context owner = context;
        return owner != null && owner.getPackageManager().hasSystemFeature(PackageManager.FEATURE_BLUETOOTH_LE);
    }
}
