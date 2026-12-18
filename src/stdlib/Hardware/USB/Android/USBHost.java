/* btrc-native-justification: bootstrap — the host activity installs USB host support from onCreate and apps ask for device permission from Java, so these two entry points stay Java. */
package dev.btrc.hardware;

import android.app.PendingIntent;
import android.content.Context;

/**
 * The USB host entry points the host activity and app Java call. The host
 * activity owns permission requests and their receivers. Library.Hardware.USB
 * reaches the devices through USBHostConnections.
 */
public final class USBHost {
    private USBHost() {}

    /** Called by the host activity's onCreate. */
    public static void install(Context owner) {
        USBHostConnections.install(owner);
    }

    /** Returns false when no matching device is attached. Inspect EXTRA_PERMISSION_GRANTED in the receiver. */
    public static boolean requestPermission(int vendor, int product, PendingIntent result) {
        return USBHostConnections.requestPermission(vendor, product, result);
    }
}
