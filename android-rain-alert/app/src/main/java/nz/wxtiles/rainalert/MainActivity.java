package nz.wxtiles.rainalert;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.Gravity;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import androidx.work.ExistingPeriodicWorkPolicy;
import androidx.work.ExistingWorkPolicy;
import androidx.work.OneTimeWorkRequest;
import androidx.work.PeriodicWorkRequest;
import androidx.work.WorkManager;

import java.util.concurrent.TimeUnit;

public final class MainActivity extends Activity {
    private static final String PERIODIC = "rain-alert-periodic";
    private static final String CHECK = "rain-alert-check";
    private TextView status;
    private SharedPreferences prefs;
    private final SharedPreferences.OnSharedPreferenceChangeListener preferenceListener =
            (preferences, key) -> refreshStatus();

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        prefs = getSharedPreferences(RainWorker.PREFS, Context.MODE_PRIVATE);
        int pad = (int) (20 * getResources().getDisplayMetrics().density);
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(pad, pad, pad, pad);
        TextView title = new TextView(this);
        title.setText("WxTiles Rain Alert");
        title.setTextSize(26);
        layout.addView(title);
        TextView description = new TextView(this);
        description.setText("New Zealand radar-led rain forecast\n\n"
                + "Alerts for estimated rain of 0.1 mm/h or more within 40 minutes at your current location. "
                + "Location stays on this device. The app downloads forecast grids from WxTiles.\n\n"
                + "Allow location all the time and notifications to receive background alerts. "
                + "Checks run about every 15 minutes but Android can delay or stop them. "
                + "Radar gaps, stale data and forecast errors are possible. This is not a warning service.");
        description.setPadding(0, pad, 0, pad);
        layout.addView(description);
        status = new TextView(this);
        status.setTextSize(16);
        status.setPadding(0, 0, 0, pad);
        layout.addView(status);
        addButton(layout, "Allow location", this::requestLocation);
        addButton(layout, "Allow notifications", this::requestNotifications);
        addButton(layout, "Open background location settings", this::openSettings);
        addButton(layout, "Start alerts", this::startAlerts);
        addButton(layout, "Check now", this::checkNow);
        addButton(layout, "Stop alerts", this::stopAlerts);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(layout);
        setContentView(scroll);
    }

    private void addButton(LinearLayout layout, String label, Runnable action) {
        Button button = new Button(this);
        button.setText(label);
        button.setGravity(Gravity.CENTER);
        button.setOnClickListener(v -> action.run());
        layout.addView(button);
    }

    @Override protected void onResume() {
        super.onResume();
        prefs.registerOnSharedPreferenceChangeListener(preferenceListener);
        refreshStatus();
    }

    @Override protected void onPause() {
        prefs.unregisterOnSharedPreferenceChangeListener(preferenceListener);
        super.onPause();
    }

    @Override public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grants) {
        super.onRequestPermissionsResult(requestCode, permissions, grants);
        refreshStatus();
    }

    private boolean hasLocation() {
        return checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) == PackageManager.PERMISSION_GRANTED
                || checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasBackgroundLocation() {
        return Build.VERSION.SDK_INT < 29 || checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
                == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasNotifications() {
        return (Build.VERSION.SDK_INT < 33 || checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                == PackageManager.PERMISSION_GRANTED)
                && getSystemService(NotificationManager.class).areNotificationsEnabled();
    }

    private void requestLocation() {
        if (!hasLocation()) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION}, 1);
        } else if (!hasBackgroundLocation() && Build.VERSION.SDK_INT == 29) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_BACKGROUND_LOCATION}, 2);
        } else if (!hasBackgroundLocation()) {
            openSettings();
        }
        refreshStatus();
    }

    private void requestNotifications() {
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 3);
        } else if (!hasNotifications()) {
            openSettings();
        }
        refreshStatus();
    }

    private void openSettings() {
        Intent intent = new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                Uri.parse("package:" + getPackageName()));
        startActivity(intent);
    }

    private void startAlerts() {
        if (!hasLocation() || !hasBackgroundLocation() || !hasNotifications()) {
            prefs.edit().putString("status", "Enable location all the time and notifications before starting.").apply();
            refreshStatus();
            return;
        }
        prefs.edit().putBoolean("enabled", true).putString("status", "Waiting for first check.").apply();
        PeriodicWorkRequest periodic = new PeriodicWorkRequest.Builder(RainWorker.class, 15, TimeUnit.MINUTES)
                .setInitialDelay(15, TimeUnit.MINUTES).build();
        WorkManager.getInstance(this).enqueueUniquePeriodicWork(PERIODIC, ExistingPeriodicWorkPolicy.UPDATE, periodic);
        checkNow();
    }

    private void checkNow() {
        if (!prefs.getBoolean("enabled", false)) {
            prefs.edit().putString("status", "Start alerts before requesting a check.").apply();
        } else {
            OneTimeWorkRequest request = new OneTimeWorkRequest.Builder(RainWorker.class)
                    .build();
            WorkManager.getInstance(this).enqueueUniqueWork(CHECK, ExistingWorkPolicy.KEEP, request);
            prefs.edit().putString("status", "Check queued.").apply();
        }
        refreshStatus();
    }

    private void stopAlerts() {
        prefs.edit().putBoolean("enabled", false).putBoolean("rainNotified", false)
                .putString("status", "Alerts stopped.").apply();
        WorkManager work = WorkManager.getInstance(this);
        work.cancelUniqueWork(PERIODIC);
        work.cancelUniqueWork(CHECK);
        NotificationManager manager = getSystemService(NotificationManager.class);
        manager.cancel(101);
        manager.cancel(102);
        refreshStatus();
    }

    private void refreshStatus() {
        if (status == null) return;
        status.setText("Alerts: " + (prefs.getBoolean("enabled", false) ? "ON" : "OFF")
                + "\nLocation: " + (hasLocation() ? "allowed" : "not allowed")
                + "\nBackground location: " + (hasBackgroundLocation() ? "allowed" : "not allowed")
                + "\nNotifications: " + (hasNotifications() ? "allowed" : "not allowed")
                + "\n\n" + prefs.getString("status", "Alerts have not been started."));
    }
}
