package nz.wxtiles.rainalert;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

final class ForecastLogic {
    private ForecastLogic() {}

    static final class Coverage {
        boolean rain;
        boolean unknown;

        void add(int value) {
            if (value == 255) rain = true;
            else if (value == 0) unknown = true;
            else if (value != 128) throw new IllegalArgumentException("Unknown alert image encoding");
        }
    }

    static int[] pixel(double latitude, double longitude, double south, double west,
                       double north, double east, int width, int height) {
        if (!Double.isFinite(latitude) || !Double.isFinite(longitude)
                || !Double.isFinite(south) || !Double.isFinite(west)
                || !Double.isFinite(north) || !Double.isFinite(east)
                || latitude < -85 || latitude > 85 || longitude < -180 || longitude > 180
                || south >= north || west >= east || west < -180 || east > 360
                || width <= 0 || height <= 0 || south <= -85 || north >= 85) {
            throw new IllegalArgumentException("Invalid forecast bounds or location");
        }
        while (longitude < west) longitude += 360;
        if (longitude >= east || latitude <= south || latitude > north) {
            throw new IllegalArgumentException("Your location is outside forecast coverage");
        }
        double yNorth = mercator(north);
        double ySouth = mercator(south);
        int x = (int) Math.floor((longitude - west) / (east - west) * width);
        int y = (int) Math.floor((yNorth - mercator(latitude)) / (yNorth - ySouth) * height);
        if (x < 0 || x >= width || y < 0 || y >= height) {
            throw new IllegalArgumentException("Your location is outside forecast coverage");
        }
        return new int[]{x, y};
    }

    private static double mercator(double latitude) {
        double radians = Math.toRadians(latitude);
        return Math.log(Math.tan(Math.PI / 4 + radians / 2));
    }

    static List<Integer> window(List<Instant> times, Instant now) {
        Instant end = now.plus(Duration.ofMinutes(40));
        int first = -1;
        for (int i = 0; i < times.size(); i++) {
            if (i > 0) {
                long gap = Duration.between(times.get(i - 1), times.get(i)).getSeconds();
                if (gap <= 0 || gap > 600) {
                    throw new IllegalArgumentException("Forecast frames are missing or out of order");
                }
            }
            if (!times.get(i).isAfter(now)) first = i;
        }
        if (first < 0) throw new IllegalArgumentException("Forecast does not cover the current time");
        List<Integer> selected = new ArrayList<>();
        for (int i = first; i < times.size(); i++) {
            selected.add(i);
            if (!times.get(i).isBefore(end)) return selected;
        }
        throw new IllegalArgumentException("Forecast does not cover the next 40 minutes");
    }

    static void validateFreshness(Instant analysis, Instant now) {
        long age = Duration.between(analysis, now).getSeconds();
        if (age < -120 || age > 20 * 60) {
            throw new IllegalArgumentException("Radar forecast is stale or has a future timestamp");
        }
    }
}
