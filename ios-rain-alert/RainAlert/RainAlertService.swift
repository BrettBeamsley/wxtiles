import BackgroundTasks
import CoreLocation
import Foundation
import OSLog
import UserNotifications

@MainActor
final class RainAlertService: ObservableObject {
    static let shared = RainAlertService()
    static let taskID = "nz.wxtiles.rainalert.refresh"
    private let prefs = UserDefaults.standard
    private let location = LocationProvider()
    private let notifications = UNUserNotificationCenter.current()
    private let logger = Logger(subsystem: "nz.wxtiles.rainalert", category: "checks")
    private var checkTask: Task<Bool, Never>?

    @Published private(set) var enabled: Bool
    @Published private(set) var status: String
    @Published private(set) var locationStatus = "Not checked"
    @Published private(set) var notificationStatus = "Not checked"

    private init() {
        let defaults = UserDefaults.standard
        enabled = defaults.bool(forKey: "enabled")
        status = defaults.string(forKey: "status") ?? "Alerts have not been started."
        location.onAuthorizationChange = { [weak self] in
            Task { await self?.refreshPermissions() }
        }
    }

    func refreshPermissions() async {
        switch location.manager.authorizationStatus {
        case .authorizedAlways: locationStatus = "Always allowed"
        case .authorizedWhenInUse: locationStatus = "Only while using; Always required"
        case .notDetermined: locationStatus = "Not requested"
        case .denied, .restricted: locationStatus = "Not allowed"
        @unknown default: locationStatus = "Unknown"
        }
        let settings = await notifications.notificationSettings()
        notificationStatus = settings.authorizationStatus == .authorized ? "Allowed" : "Not allowed"
    }

    func requestLocation() {
        location.requestPermission()
    }

    func requestNotifications() async {
        do {
            let granted = try await notifications.requestAuthorization(options: [.alert, .sound])
            if !granted { setStatus("Notifications are not enabled. Open Settings to change permission.") }
        } catch {
            setStatus("Notification permission failed: \(error.localizedDescription)")
        }
        await refreshPermissions()
    }

    private func setStatus(_ text: String) {
        status = text
        prefs.set(text, forKey: "status")
    }

    func start() async {
        await refreshPermissions()
        guard location.manager.authorizationStatus == .authorizedAlways,
              (await notifications.notificationSettings()).authorizationStatus == .authorized else {
            setStatus("Enable location Always and notifications before starting.")
            return
        }
        enabled = true
        prefs.set(true, forKey: "enabled")
        do {
            try schedule()
        } catch {
            enabled = false
            prefs.set(false, forKey: "enabled")
            setStatus("Could not schedule background checks: \(error.localizedDescription)")
            return
        }
        _ = await check()
    }

    func schedule() throws {
        guard enabled else { return }
        let request = BGAppRefreshTaskRequest(identifier: Self.taskID)
        request.earliestBeginDate = Date(timeIntervalSinceNow: 15 * 60)
        try BGTaskScheduler.shared.submit(request)
    }

    func stop() {
        enabled = false
        prefs.set(false, forKey: "enabled")
        prefs.set(false, forKey: "rainNotified")
        checkTask?.cancel()
        BGTaskScheduler.shared.cancel(taskRequestWithIdentifier: Self.taskID)
        notifications.removePendingNotificationRequests(withIdentifiers: ["rain", "availability"])
        notifications.removeDeliveredNotifications(withIdentifiers: ["rain", "availability"])
        setStatus("Alerts stopped.")
    }

    func check() async -> Bool {
        guard enabled else {
            setStatus("Start alerts before requesting a check.")
            return false
        }
        if let current = checkTask { return await current.value }
        let task = Task { await performCheck() }
        checkTask = task
        let result = await withTaskCancellationHandler(operation: {
            await task.value
        }, onCancel: {
            task.cancel()
        })
        checkTask = nil
        return result
    }

    private func notify(id: String, title: String, body: String) async throws {
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        content.sound = .default
        try await notifications.add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
    }

    private func performCheck() async -> Bool {
        do {
            guard (await notifications.notificationSettings()).authorizationStatus == .authorized else {
                throw AlertError(message: "Notifications are not enabled")
            }
            let current = try await location.get()
            let result = try await ForecastClient().check(location: current, now: Date())
            guard LocationProvider.usable(current) else {
                throw AlertError(message: "Location became stale during the check")
            }
            try Task.checkCancellation()
            guard enabled else { return false }
            notifications.removeDeliveredNotifications(withIdentifiers: ["availability"])
            let message: String
            if result.rain {
                message = "Rain forecast within 40 minutes, or possibly already falling."
                    + (result.unknown ? " Some forecast coverage is missing." : "")
                if !prefs.bool(forKey: "rainNotified") {
                    try await notify(id: "rain", title: "Rain may be near", body: message)
                    if !enabled {
                        notifications.removeDeliveredNotifications(withIdentifiers: ["rain"])
                        notifications.removePendingNotificationRequests(withIdentifiers: ["rain"])
                        return false
                    }
                    try Task.checkCancellation()
                    prefs.set(true, forKey: "rainNotified")
                }
            } else if result.unknown {
                message = "Rain check inconclusive: some radar coverage is missing."
                try await notify(id: "availability", title: "Rain check inconclusive", body: message)
                if !enabled {
                    notifications.removeDeliveredNotifications(withIdentifiers: ["availability"])
                    notifications.removePendingNotificationRequests(withIdentifiers: ["availability"])
                    return false
                }
            } else {
                message = "No rain detected in the next 40 minutes."
                prefs.set(false, forKey: "rainNotified")
            }
            try Task.checkCancellation()
            guard enabled else { return false }
            setStatus("\(message) Radar: \(result.analysis.formatted()). Checked: \(Date().formatted()).")
            return true
        } catch is CancellationError {
            logger.info("Rain check cancelled")
            return false
        } catch {
            logger.error("Rain check failed: \(error.localizedDescription, privacy: .public)")
            guard enabled, !Task.isCancelled else { return false }
            let message = error.localizedDescription
            setStatus("Rain check unavailable: \(message). Checked: \(Date().formatted()).")
            do {
                try await notify(id: "availability", title: "Rain alerts unavailable", body: message)
                if !enabled {
                    notifications.removeDeliveredNotifications(withIdentifiers: ["availability"])
                    notifications.removePendingNotificationRequests(withIdentifiers: ["availability"])
                }
            } catch {
                logger.error("Availability notification failed: \(error.localizedDescription, privacy: .public)")
                setStatus("Rain check unavailable: \(message). Notification failed: \(error.localizedDescription)")
            }
            return false
        }
    }

    func backgroundCheck() async -> Bool {
        guard enabled else { return true }
        do {
            try schedule()
        } catch {
            logger.error("Background scheduling failed: \(error.localizedDescription, privacy: .public)")
            setStatus("Could not schedule the next background check: \(error.localizedDescription)")
            do {
                try await notify(id: "availability", title: "Rain alerts unavailable",
                                 body: "Could not schedule the next background check. Open the app.")
                if !enabled {
                    notifications.removeDeliveredNotifications(withIdentifiers: ["availability"])
                    notifications.removePendingNotificationRequests(withIdentifiers: ["availability"])
                }
            } catch {
                logger.error("Scheduling notification failed: \(error.localizedDescription, privacy: .public)")
                setStatus("Background scheduling and notification failed: \(error.localizedDescription)")
            }
            return false
        }
        return await check()
    }
}
