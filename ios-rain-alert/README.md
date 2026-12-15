# WxTiles Rain Alert for iPhone

This is an experimental iPhone counterpart to the Android Rain Alert app. It
checks the standard radar-led pySTEPS forecast at the phone's current location
and issues a local notification for estimated rain of at least 0.1 mm/h within
40 minutes, including rain that may already be falling. As on Android, the
10-minute frames bracket the time window, so an alert may be early. Dry, rainy
and missing coverage remain distinct; stale data and unavailable forecasts are
reported rather than treated as dry.

**Important:** this project has not yet been built or tested on a Mac or iPhone.
It is not a warning-quality service. iOS determines if and when background
refresh runs: the requested 15 minutes is only an earliest time, not an
interval or a guarantee. Checks can be substantially delayed or never run,
including after the app is force-quit, with Background App Refresh disabled,
in Low Power Mode, or with poor connectivity. Location acquisition and the
short time allotted for a background task can also prevent a check. There is
no guarantee of notice or of an availability notification; open the app to
check the last status. On-device alerts cannot warn if iOS does not run the app.

Radar extrapolation cannot predict rain initiation or changes in intensity;
rain rates are approximate, the grid is several kilometres across and coverage
does not include every location in New Zealand. WxTiles is not an official
warning service. Location stays on the device and is not included in forecast
requests; GitHub Pages receives normal network information such as the IP
address.

## Build and install

Requires a Mac with Xcode 15 or newer, an iPhone running iOS 16 or newer, and
an Apple account. Open `RainAlert.xcodeproj`, select the **RainAlert** target,
and choose your team under **Signing & Capabilities**. If necessary, choose a
unique bundle identifier. Connect the iPhone, select it as the run destination,
and run the app. A free personal team can have provisioning and expiry limits;
TestFlight or App Store distribution requires Apple's developer program.

1. Tap **Allow location**, approve location while using the app, then tap it
   again and choose **Always** (or select Always in Settings).
2. Tap **Allow notifications** and allow alerts.
3. Ensure Background App Refresh is enabled in iOS Settings.
4. Tap **Start alerts** for an immediate check. **Check now** performs another
   check; **Stop alerts** cancels the scheduled task and notifications.

Open the app regularly, and reopen it after force-quitting. The status includes
the last radar time and check time. Test on a real device: a simulator does not
establish real-world background scheduling or location/notification behavior.
The app fetches the published `main/nowcast/manifest.json` and the `alertImage`
paths of its `radar_mean` frames; if those images are not published, the check
reports unavailable.

## Tests

In Xcode select an iPhone simulator and use Product > Test. Alternatively:

```sh
xcodebuild -project RainAlert.xcodeproj -scheme RainAlert \
  -destination 'platform=iOS Simulator,name=iPhone 16' test
```

Choose a simulator installed with the local Xcode version. These unit tests
cover forecast windows, freshness, coverage, coordinate mapping and image
orientation; they do not prove that background checks or notifications work.
