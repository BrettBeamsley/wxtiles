package nz.wxtiles.rainalert;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.Bundle;
import android.os.Looper;
import android.os.SystemClock;

import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;

final class CurrentLocation {
    static Location get(Context context) throws InterruptedException {
        if (context.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED
                && context.checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            throw new IllegalStateException("Location permission is not enabled");
        }
        LocationManager manager = (LocationManager) context.getSystemService(Context.LOCATION_SERVICE);
        List<String> providers = manager.getProviders(true);
        Location best = null;
        for (String provider : providers) {
            try {
                Location location = manager.getLastKnownLocation(provider);
                if (usable(location) && (best == null
                        || location.getElapsedRealtimeNanos() > best.getElapsedRealtimeNanos())) best = location;
            } catch (IllegalArgumentException | SecurityException ignored) {
                // A provider can disappear or require a more precise permission.
            }
        }
        if (best != null) return best;

        AtomicReference<Location> result = new AtomicReference<>();
        CountDownLatch latch = new CountDownLatch(1);
        LocationListener listener = new LocationListener() {
            @Override public void onLocationChanged(Location location) {
                if (usable(location)) {
                    result.set(location);
                    latch.countDown();
                }
            }
            @Override public void onStatusChanged(String provider, int status, Bundle extras) {}
            @Override public void onProviderEnabled(String provider) {}
            @Override public void onProviderDisabled(String provider) {}
        };
        boolean requested = false;
        try {
            for (String provider : providers) {
                if (LocationManager.PASSIVE_PROVIDER.equals(provider)) continue;
                try {
                    manager.requestLocationUpdates(provider, 0, 0, listener, Looper.getMainLooper());
                    requested = true;
                } catch (IllegalArgumentException | SecurityException ignored) {
                    // A provider can disappear or require a more precise permission.
                }
            }
            if (!requested) throw new IllegalStateException("No permitted location provider is available");
            latch.await(25, TimeUnit.SECONDS);
            if (result.get() == null) throw new IllegalStateException("Could not obtain a recent location");
            return result.get();
        } finally {
            manager.removeUpdates(listener);
        }
    }

    static boolean usable(Location location) {
        if (location == null || !location.hasAccuracy() || location.getAccuracy() > 10000) return false;
        long age = SystemClock.elapsedRealtimeNanos() - location.getElapsedRealtimeNanos();
        return age >= 0 && age <= TimeUnit.MINUTES.toNanos(5);
    }
}
