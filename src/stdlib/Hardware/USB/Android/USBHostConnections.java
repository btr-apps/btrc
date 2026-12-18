/* btrc-native-justification: hardware — UsbManager comes from Context.getSystemService and lists devices in a HashMap, interrupt transfers need UsbRequest with a direct ByteBuffer and a timer, and each connection's interfaces and transfers must stay serialized; the Java projection can express none of these. */
package dev.btrc.hardware;

import android.app.PendingIntent;
import android.content.Context;
import android.content.pm.PackageManager;
import android.hardware.usb.UsbConstants;
import android.hardware.usb.UsbDevice;
import android.hardware.usb.UsbDeviceConnection;
import android.hardware.usb.UsbEndpoint;
import android.hardware.usb.UsbInterface;
import android.hardware.usb.UsbManager;
import android.hardware.usb.UsbRequest;
import android.os.Build;
import java.nio.ByteBuffer;
import java.util.HashMap;
import java.util.concurrent.TimeoutException;

/**
 * The open USB connections of Library.Hardware.USB's Android provider
 * (USBHostProvider.btrc), each named by a positive number the provider uses as
 * the device's handle. The provider checks every argument, copies the bytes
 * and maps failures to errno values; this class keeps what btrc cannot reach:
 * the UsbManager, the claimed interfaces of each connection and its transfers,
 * one at a time.
 */
public final class USBHostConnections {
    private static volatile Context context;
    private static final HashMap<Integer, Connection> open = new HashMap<>();
    private static int last;

    private USBHostConnections() {}

    static void install(Context owner) {
        context = owner.getApplicationContext();
    }

    private static UsbManager manager() {
        Context owner = context;
        return owner == null ? null : (UsbManager)owner.getSystemService(Context.USB_SERVICE);
    }

    /** Whether the installed Context's device has USB host hardware. */
    public static boolean available() {
        Context owner = context;
        return owner != null && owner.getPackageManager().hasSystemFeature(PackageManager.FEATURE_USB_HOST);
    }

    /** The usbfs path of the attached device with this identity whose path sorts first, or null. */
    public static String find(int vendor, int product) {
        UsbManager usb = manager();
        if (usb == null) return null;
        String first = null;
        for (UsbDevice device : usb.getDeviceList().values()) {
            String name = device.getDeviceName();
            if (device.getVendorId() == vendor && device.getProductId() == product
                    && (first == null || first.compareTo(name) > 0)) first = name;
        }
        return first;
    }

    static boolean requestPermission(int vendor, int product, PendingIntent result) {
        UsbManager usb = manager();
        String name = find(vendor, product);
        UsbDevice device = name == null || usb == null ? null : usb.getDeviceList().get(name);
        if (device == null) return false;
        usb.requestPermission(device, result);
        return true;
    }

    /** Opens a device the user has allowed; returns its number, or -1 when it is gone, not allowed or refused. */
    public static int open(String location) {
        UsbManager usb = manager();
        UsbDevice device = usb == null ? null : usb.getDeviceList().get(location);
        if (device == null || !usb.hasPermission(device)) return -1;
        UsbDeviceConnection connection = usb.openDevice(device);
        if (connection == null) return -1;
        synchronized (open) {
            do {
                last = last == Integer.MAX_VALUE ? 1 : last + 1;
            } while (open.containsKey(last));
            open.put(last, new Connection(device, connection));
            return last;
        }
    }

    private static Connection connection(int handle) {
        synchronized (open) {
            return open.get(handle);
        }
    }

    /** Claims interface number with alternate setting 0, forcing its kernel driver off. */
    public static boolean claim(int handle, int number) {
        Connection connection = connection(handle);
        return connection != null && connection.claim(number);
    }

    /** Releases a claimed interface. */
    public static boolean unclaim(int handle, int number) {
        Connection connection = connection(handle);
        return connection != null && connection.unclaim(number);
    }

    /** Closes the connection; the number is never valid again. */
    public static void release(int handle) {
        Connection connection;
        synchronized (open) {
            connection = open.remove(handle);
        }
        if (connection != null) connection.close();
    }

    /** A control transfer of buffer.length bytes; the count, or a negative status. */
    public static int control(int handle, int type, int request, int value, int index, byte[] buffer, int timeout) {
        Connection connection = connection(handle);
        return connection == null ? -9 : connection.control(type, request, value, index, buffer, timeout);
    }

    /** A bulk or interrupt transfer on a claimed interface's endpoint; the count, or a negative errno. */
    public static int transfer(int handle, int address, byte[] buffer, int timeout) {
        Connection connection = connection(handle);
        return connection == null ? -9 : connection.transfer(address, buffer, timeout);
    }

    private static final class Connection {
        private final UsbDevice device;
        private final UsbDeviceConnection connection;
        private final HashMap<Integer, UsbInterface> claimed = new HashMap<>();

        Connection(UsbDevice device, UsbDeviceConnection connection) {
            this.device = device;
            this.connection = connection;
        }

        synchronized boolean claim(int number) {
            if (claimed.containsKey(number)) return false;
            for (int n = 0; n < device.getInterfaceCount(); ++n) {
                UsbInterface iface = device.getInterface(n);
                if (iface.getId() == number && iface.getAlternateSetting() == 0) {
                    if (!connection.claimInterface(iface, true)) return false;
                    claimed.put(number, iface);
                    return true;
                }
            }
            return false;
        }

        synchronized boolean unclaim(int number) {
            UsbInterface iface = claimed.get(number);
            if (iface == null || !connection.releaseInterface(iface)) return false;
            claimed.remove(number);
            return true;
        }

        synchronized void close() {
            connection.close();
            claimed.clear();
        }

        synchronized int control(int type, int request, int value, int index, byte[] buffer, int timeout) {
            return connection.controlTransfer(type, request, value, index, buffer, buffer.length, timeout);
        }

        synchronized int transfer(int address, byte[] buffer, int timeout) {
            for (UsbInterface iface : claimed.values()) {
                for (int n = 0; n < iface.getEndpointCount(); ++n) {
                    UsbEndpoint ep = iface.getEndpoint(n);
                    if (ep.getAddress() != address) continue;
                    if (ep.getType() == UsbConstants.USB_ENDPOINT_XFER_BULK)
                        return connection.bulkTransfer(ep, buffer, buffer.length, timeout);
                    if (ep.getType() == UsbConstants.USB_ENDPOINT_XFER_INT) return interrupt(ep, buffer, timeout);
                    return -22;
                }
            }
            return -2;
        }

        @SuppressWarnings("deprecation") // queue(buffer, length) supports Android 7 as well.
        private int interrupt(UsbEndpoint ep, byte[] bytes, int timeout) {
            boolean input = ep.getDirection() == UsbConstants.USB_DIR_IN;
            ByteBuffer buffer = ByteBuffer.allocateDirect(bytes.length);
            if (!input) { buffer.put(bytes); buffer.flip(); }
            UsbRequest request = new UsbRequest();
            try {
                if (!request.initialize(connection, ep) || !request.queue(buffer, bytes.length)) return -5;
                boolean expired = false;
                UsbRequest completed;
                if (timeout == 0) {
                    completed = connection.requestWait();
                } else if (Build.VERSION.SDK_INT >= 26) {
                    try {
                        completed = connection.requestWait(timeout);
                    } catch (TimeoutException elapsed) {
                        request.cancel();
                        connection.requestWait();
                        return -110;
                    }
                } else {
                    /* requestWait(long) arrived in API 26. Cancel from a timer
                     * and reap before another request can use the connection. */
                    java.util.concurrent.atomic.AtomicBoolean deadline = new java.util.concurrent.atomic.AtomicBoolean();
                    java.util.Timer timer = new java.util.Timer(true);
                    java.util.TimerTask alarm = new java.util.TimerTask() {
                        public void run() {
                            synchronized (deadline) {
                                if (deadline.get()) return;
                                deadline.set(true);
                                request.cancel();
                            }
                        }
                    };
                    try {
                        timer.schedule(alarm, timeout);
                        completed = connection.requestWait();
                    } finally {
                        synchronized (deadline) {
                            expired = deadline.getAndSet(true);
                        }
                        timer.cancel();
                    }
                }
                if (expired) return -110;
                if (completed != request) return -5;
                int count = buffer.position();
                if (input) { buffer.flip(); buffer.get(bytes, 0, count); }
                return count;
            } finally {
                request.close();
            }
        }
    }
}
