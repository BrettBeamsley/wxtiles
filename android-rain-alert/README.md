# WxTiles Rain Alert for Android

This experimental app checks the standard WXTILES radar-led pySTEPS forecast at
the phone's current location. It alerts when any checked frame for the next
40 minutes indicates at least 0.1 mm/h, including rain that may already be
falling. It checks the frame immediately before now and the frame at or after
the end of the window, so the 10-minute forecast sampling can make the alert
early. It does not estimate an exact arrival time.

## Important limitations

- **Not a warning-quality service.** Radar extrapolation cannot predict rain
  initiation or changes in intensity, and the radar-to-rain conversion is
  approximate. The grid is several kilometres across and may not represent
  the weather at your exact position.
- Android WorkManager requests checks every 15 minutes; battery restrictions,
  background location limits, network loss and force-stop can delay or prevent
  checks. There is no guarantee of 30-40 minutes' notice. Open the app after a
  force-stop, and allow unrestricted battery use if your device offers it.
- The underlying forecast and radar can be delayed. The app rejects radar
  older than 20 minutes, insufficient forecast horizons, unavailable alert
  images and positions outside the common forecast grid. A missing radar pixel
  is unknown, never treated as dry. If possible, an availability notification
  reports problems; disabled notifications cannot report their own failure.
- The forecast covers only the common WXTILES domain, not necessarily every
  location in New Zealand. WXTILES is not an official weather warning service.
- The app does not upload GPS coordinates or retain location history. Forecast
  files are downloaded from GitHub Pages; that service receives normal network
  connection information such as the device's IP address.

## Build and install

Requires Android Studio or Android SDK platform 35 and JDK 17.
Open this directory as an Android Studio project and build the `app` debug
APK, or run `.\gradlew.bat :app:assembleDebug :app:testDebugUnitTest` here on
Windows (`./gradlew` on macOS/Linux). The wrapper downloads Gradle 8.9 and
verifies its checksum. Install the
resulting `app/build/outputs/apk/debug/app-debug.apk` on an Android 8.0 or
newer phone. A debug APK is not a Play Store release.

1. Open the app and allow location. On Android 11 and newer, use **Open
   background location settings**, then choose **Allow all the time** under
   Permissions > Location. On Android 10, tap **Allow location** again to
   request background access.
2. Allow notifications and ensure the Rain alerts notification channel is
   enabled.
3. Tap **Start alerts**. The first check is queued immediately; its result
   appears in the app. **Check now** queues another check, and **Stop alerts**
   cancels checks and notifications.

The app uses the published `main/nowcast/manifest.json` and the `alertImage`
paths of its `radar_mean` frames. The forecast generator in this branch must be
deployed to GitHub Pages before this version of the app can work with the
public endpoint. Older deployments lack alert images and are reported as
unavailable, rather than being interpreted as dry.

Alert images are north-up, grid-aligned 8-bit grayscale PNGs: 0 means missing,
128 means estimated rain below 0.1 mm/h, and 255 means at least 0.1 mm/h. They
are generated only for the first 60 minutes, where the standard blend is
entirely radar extrapolation. Each manifest names immutable per-run images.
