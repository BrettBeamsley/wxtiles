package nz.wxtiles.rainalert;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.location.Location;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;

final class ForecastClient {
    private static final String BASE = "https://brettbeamsley.github.io/wxtiles/main/nowcast/";

    static final class Result {
        final boolean rain;
        final boolean unknown;
        final Instant analysis;
        Result(boolean rain, boolean unknown, Instant analysis) {
            this.rain = rain;
            this.unknown = unknown;
            this.analysis = analysis;
        }
    }

    Result check(Location location, Instant now) throws IOException, JSONException {
        JSONObject manifest = new JSONObject(new String(
                download(BASE + "manifest.json?t=" + now.toEpochMilli(), 2_000_000),
                StandardCharsets.UTF_8));
        if (manifest.getInt("schemaVersion") != 3
                || !manifest.getString("product").equals("radar-wrf-pysteps-blend")
                || !manifest.getJSONObject("grid").getString("crs").equals("EPSG:3857")
                || !manifest.getJSONObject("grid").getBoolean("northUp")) {
            throw new IOException("Unsupported forecast format");
        }
        Instant analysis = Instant.parse(manifest.getString("analysisTime"));
        ForecastLogic.validateFreshness(analysis, now);
        JSONArray bounds = manifest.getJSONArray("bounds");
        JSONArray southWest = bounds.getJSONArray(0);
        JSONArray northEast = bounds.getJSONArray(1);
        JSONArray shape = manifest.getJSONObject("grid").getJSONArray("shape");
        int height = shape.getInt(0), width = shape.getInt(1);
        if (width > 4096 || height > 4096) throw new IOException("Forecast grid is too large");
        int[] pixel = ForecastLogic.pixel(location.getLatitude(), location.getLongitude(),
                southWest.getDouble(0), southWest.getDouble(1), northEast.getDouble(0),
                northEast.getDouble(1), width, height);
        JSONArray products = manifest.getJSONArray("products");
        JSONObject product = null;
        for (int i = 0; i < products.length(); i++) {
            JSONObject candidate = products.getJSONObject(i);
            if (candidate.getString("id").equals("radar_mean")) product = candidate;
        }
        if (product == null) throw new IOException("Radar forecast product is unavailable");
        JSONArray frames = product.getJSONArray("frames");
        List<Instant> times = new ArrayList<>();
        for (int i = 0; i < frames.length(); i++) {
            times.add(Instant.parse(frames.getJSONObject(i).getString("validTime")));
        }
        ForecastLogic.Coverage coverage = new ForecastLogic.Coverage();
        List<Integer> selected = ForecastLogic.window(times, now);
        for (int index : selected) {
            JSONObject frame = frames.getJSONObject(index);
            int lead = frame.getInt("leadMinutes");
            if (lead < 0 || lead > 60 || frame.getDouble("radarWeight") != 1.0
                    || !analysis.plusSeconds(lead * 60L).equals(times.get(index))) {
                throw new IOException("Alert frame is not a valid radar forecast");
            }
            if (!frame.has("alertImage")) {
                throw new IOException("Alert data is not published yet");
            }
            String path = frame.getString("alertImage");
            if (!path.matches("runs/[A-Za-z0-9_-]+/alert_[0-9]{3}\\.png")) {
                throw new IOException("Invalid alert image path");
            }
            byte[] data = download(BASE + path, 4_000_000);
            BitmapFactory.Options options = new BitmapFactory.Options();
            options.inJustDecodeBounds = true;
            BitmapFactory.decodeByteArray(data, 0, data.length, options);
            if (options.outWidth != width || options.outHeight != height) {
                throw new IOException("Alert image dimensions do not match the forecast");
            }
            Bitmap bitmap = BitmapFactory.decodeByteArray(data, 0, data.length);
            if (bitmap == null) throw new IOException("Could not decode alert data");
            try {
                if (bitmap.getWidth() != width || bitmap.getHeight() != height) {
                    throw new IOException("Alert image dimensions do not match the forecast");
                }
                coverage.add(Color.red(bitmap.getPixel(pixel[0], pixel[1])));
            } finally {
                bitmap.recycle();
            }
        }
        Instant finished = Instant.now();
        ForecastLogic.validateFreshness(analysis, finished);
        if (!selected.containsAll(ForecastLogic.window(times, finished))) {
            throw new IOException("Forecast window changed during the check; retrying");
        }
        return new Result(coverage.rain, coverage.unknown, analysis);
    }

    private byte[] download(String address, int limit) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(address).openConnection();
        connection.setConnectTimeout(15000);
        connection.setReadTimeout(15000);
        connection.setInstanceFollowRedirects(false);
        connection.setRequestProperty("Cache-Control", "no-cache");
        try {
            int status = connection.getResponseCode();
            if (status != 200) throw new IOException("Forecast server returned HTTP " + status);
            try (InputStream input = connection.getInputStream();
                 ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                byte[] buffer = new byte[8192];
                int count;
                while ((count = input.read(buffer)) != -1) {
                    if (output.size() + count > limit) throw new IOException("Forecast response is too large");
                    output.write(buffer, 0, count);
                }
                return output.toByteArray();
            }
        } finally {
            connection.disconnect();
        }
    }
}
