import BackgroundTasks
import SwiftUI
import UIKit
import UserNotifications

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        BGTaskScheduler.shared.register(forTaskWithIdentifier: RainAlertService.taskID, using: nil) { task in
            guard let refresh = task as? BGAppRefreshTask else {
                task.setTaskCompleted(success: false)
                return
            }
            let work = Task { @MainActor in
                let success = await RainAlertService.shared.backgroundCheck()
                refresh.setTaskCompleted(success: success)
            }
            refresh.expirationHandler = { work.cancel() }
        }
        return true
    }

    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }
}

@main
struct RainAlertApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @Environment(\.scenePhase) private var scenePhase
    @StateObject private var service = RainAlertService.shared

    var body: some Scene {
        WindowGroup {
            ContentView(service: service)
                .task { await service.refreshPermissions() }
                .onChange(of: scenePhase) { phase in
                    if phase == .active { Task { await service.refreshPermissions() } }
                }
        }
    }
}

struct ContentView: View {
    @ObservedObject var service: RainAlertService
    @Environment(\.openURL) private var openURL

    var body: some View {
        NavigationView {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text("New Zealand radar-led rain forecast")
                        .font(.headline)
                    Text("Alerts for estimated rain of 0.1 mm/h or more within 40 minutes at your current location. Location stays on this device; the app downloads forecast grids from WxTiles.")
                    Text("iOS decides when background checks run and may delay or skip them. Alerts are not guaranteed. Radar gaps, stale data and forecast errors are possible. This is not a warning service.")
                    Text("Alerts: \(service.enabled ? "ON" : "OFF")\nLocation: \(service.locationStatus)\nNotifications: \(service.notificationStatus)\n\n\(service.status)")
                        .accessibilityIdentifier("status")
                    Button("Allow location") { service.requestLocation() }
                    Button("Allow notifications") { Task { await service.requestNotifications() } }
                    Button("Open app settings") {
                        if let url = URL(string: UIApplication.openSettingsURLString) { openURL(url) }
                    }
                    Button("Start alerts") { Task { await service.start() } }
                    Button("Check now") { Task { _ = await service.check() } }
                    Button("Stop alerts") { service.stop() }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding()
            }
            .navigationTitle("WxTiles Rain Alert")
        }
    }
}
