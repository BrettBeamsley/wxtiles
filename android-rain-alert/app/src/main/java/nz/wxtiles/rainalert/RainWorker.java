package nz.wxtiles.rainalert;

import android.Manifest;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.location.Location;
import android.os.Build;
import android.util.Log;

import androidx.annotation.NonNull;
import androidx.core.app.NotificationCompat;
import androidx.work.Worker;
import androidx.work.WorkerParameters;

import org.json.JSONException;

import java.io.IOException;
import java.time.DateTimeException;
import java.time.Instant;

public final class RainWorker extends Worker {
    static final String PREFS = "rain-alert";
    private static final String RAIN_CHANNEL = "rain";
    private static final String ERROR_CHANNEL = "availability";
    private static final int RAIN_ID = 101;
    private static final int ERROR_ID = 102;

    public RainWorker(@NonNull Context context, @NonNull WorkerParameters parameters) {
        super(context, parameters);
    }

    @NonNull @Override public Result doWork() {
        Context context = getApplicationContext();
        SharedPreferences prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        if (!prefs.getBoolean("enabled", false)) return Result.success();
        try {
            createChannels(context);
            if ((Build.VERSION.SDK_INT >= 33
                    && context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                    != PackageManager.PERMISSION_GRANTED)
                    || !context.getSystemService(NotificationManager.class).areNotificationsEnabled()
                    || context.getSystemService(NotificationManager.class).getNotificationChannel(RAIN_CHANNEL)
                    .getImportance() == NotificationManager.IMPORTANCE_NONE) {
                throw new IllegalStateException("Notifications are not enabled");
            }
            if (Build.VERSION.SDK_INT >= 29
                    && context.checkSelfPermission(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
                    != PackageManager.PERMISSION_GRANTED) {
                throw new IllegalStateException("Allow location all the time in Android settings");
            }
            Location location = CurrentLocation.get(context);
            ForecastClient.Result result = new ForecastClient().check(location, Instant.now());
            if (!CurrentLocation.usable(location)) {
                throw new IllegalStateException("Location became stale during the check");
            }
            if (isStopped() || !prefs.getBoolean("enabled", false)) return Result.success();
            NotificationManager manager = context.getSystemService(NotificationManager.class);
            manager.cancel(ERROR_ID);
            String state;
            if (result.rain) {
                state = "Rain forecast within 40 minutes, or possibly already falling."
                        + (result.unknown ? " Some forecast coverage is missing." : "");
                if (!prefs.getBoolean("rainNotified", false)) {
                    notify(context, RAIN_CHANNEL, RAIN_ID, "Rain may be near", state);
                    prefs.edit().putBoolean("rainNotified", true).apply();
                }
            } else if (result.unknown) {
                state = "Rain check inconclusive: some radar coverage is missing.";
                notify(context, ERROR_CHANNEL, ERROR_ID, "Rain check inconclusive", state);
            } else {
                state = "No rain detected in the next 40 minutes.";
                prefs.edit().putBoolean("rainNotified", false).apply();
            }
            prefs.edit().putString("status", state + " Radar: " + result.analysis
                    + ". Checked: " + Instant.now()).apply();
            return Result.success();
        } catch (IOException | JSONException | DateTimeException | IllegalArgumentException | IllegalStateException
                 | SecurityException error) {
            Log.w("WxTilesRainAlert", "Rain check failed", error);
            if (!isStopped() && prefs.getBoolean("enabled", false)) {
                String message = error.getMessage() == null ? error.getClass().getSimpleName() : error.getMessage();
                prefs.edit().putString("status", "Rain check unavailable: " + message
                        + ". Checked: " + Instant.now()).apply();
                notify(context, ERROR_CHANNEL, ERROR_ID, "Rain alerts unavailable", message);
            }
            return Result.retry();
        } catch (InterruptedException error) {
            Thread.currentThread().interrupt();
            Log.w("WxTilesRainAlert", "Rain check interrupted", error);
            return Result.retry();
        }
    }

    static void notify(Context context, String channel, int id, String title, String text) {
        createChannels(context);
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        Intent intent = new Intent(context, MainActivity.class);
        PendingIntent pending = PendingIntent.getActivity(context, 0, intent,
                PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        if (Build.VERSION.SDK_INT >= 33
                && context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS)
                != PackageManager.PERMISSION_GRANTED) {
            Log.w("WxTilesRainAlert", "Notification permission is not enabled");
            return;
        }
        manager.notify(id, new NotificationCompat.Builder(context, channel)
                .setSmallIcon(android.R.drawable.ic_dialog_info)
                .setContentTitle(title).setContentText(text)
                .setStyle(new NotificationCompat.BigTextStyle().bigText(text))
                .setContentIntent(pending).setAutoCancel(true).build());
    }

    private static void createChannels(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        manager.createNotificationChannel(new NotificationChannel(RAIN_CHANNEL, "Rain alerts",
                NotificationManager.IMPORTANCE_DEFAULT));
        manager.createNotificationChannel(new NotificationChannel(ERROR_CHANNEL, "Forecast availability",
                NotificationManager.IMPORTANCE_LOW));
    }
}
