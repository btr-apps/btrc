// btrc-native-justification: bootstrap — the AudioDeviceCallback must be a Java
// subclass registered from the activity, which the Java projection cannot declare.
package dev.btrc.media;

import android.content.Context;
import android.media.AudioDeviceCallback;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.os.Handler;
import android.os.HandlerThread;

/**
 * The AudioDeviceCallback half of Library.Media.Audio's device watcher. It
 * counts devices arriving and leaving for the native watcher, on a thread of
 * its own so nothing runs on the UI thread. The host activity installs it.
 */
public final class AudioDeviceChanges {
    private static volatile Context context;
    private static HandlerThread thread;
    private static AudioDeviceCallback callback;

    private AudioDeviceChanges() {
    }

    public static void install(Context owner) {
        context = owner.getApplicationContext();
        try {
            nativeInstall();
        } catch (UnsatisfiedLinkError absent) {
            // The activity can host a program that doesn't import Library.Media.Audio.
        }
    }

    private static native void nativeInstall();

    private static native void nativeChanged();

    /** Starts the callback. False when there is no AudioManager. */
    private static synchronized boolean start() {
        Context owner = context;
        AudioManager audio = owner == null ? null : (AudioManager)owner.getSystemService(Context.AUDIO_SERVICE);
        if (audio == null) return false;
        if (callback == null) {
            thread = new HandlerThread("btrc audio devices");
            thread.start();
            callback = new AudioDeviceCallback() {
                @Override
                public void onAudioDevicesAdded(AudioDeviceInfo[] devices) {
                    nativeChanged();
                }

                @Override
                public void onAudioDevicesRemoved(AudioDeviceInfo[] devices) {
                    nativeChanged();
                }
            };
            audio.registerAudioDeviceCallback(callback, new Handler(thread.getLooper()));
        }
        return true;
    }

    private static synchronized void stop() {
        Context owner = context;
        AudioManager audio = owner == null ? null : (AudioManager)owner.getSystemService(Context.AUDIO_SERVICE);
        if (audio != null && callback != null) audio.unregisterAudioDeviceCallback(callback);
        callback = null;
        if (thread != null) {
            thread.quitSafely();
            thread = null;
        }
    }
}
