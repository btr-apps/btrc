package dev.btrc.probe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.Intent;
import android.os.Bundle;
import dev.btrc.shim.PickerActivity;

/** Starts one conformance case per process. A missing selector would run
 * every case, including the system picker, with the wrong input path. */
public final class Runner extends Instrumentation {
    static volatile Instrumentation current;
    static volatile boolean picker;
    private String[] given;
    private String pickerRun;

    @Override
    public void onCreate(Bundle arguments) {
        super.onCreate(arguments);
        given = arguments.getString("arguments", "").split(",", -1);
        int index = 0;
        while (index < given.length && given[index].indexOf('=') > 0) {
            String prefix = "BTRC_PICKER_RUN=";
            if (given[index].startsWith(prefix)) { pickerRun = given[index].substring(prefix.length()); }
            index++;
        }
        if (index < given.length && given[index].equals("--")) { index++; }
        if (index != given.length - 1 || given[index].isEmpty() || given[index].contains("=")) {
            throw new IllegalArgumentException("expected one conformance case");
        }
        picker = given[index].equals("picker.directory");
        if (picker && (pickerRun == null || pickerRun.isEmpty())) {
            throw new IllegalArgumentException("the folder picker requires a run identifier");
        }
        current = this;
        start();
    }

    @Override
    public Activity newActivity(ClassLoader loader, String name, Intent intent)
            throws InstantiationException, IllegalAccessException, ClassNotFoundException {
        if (picker && name.equals("dev.btrc.shim.ShimActivity")) {
            return new PickerActivity();
        }
        return super.newActivity(loader, name, intent);
    }

    @Override
    public void onStart() {
        Intent intent = new Intent(Intent.ACTION_MAIN);
        intent.setClassName(getTargetContext(), "dev.btrc.shim.ShimActivity");
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        intent.putExtra("arguments", given);
        if (picker) { intent.putExtra("pickerRun", pickerRun); }
        startActivitySync(intent);
    }
}
