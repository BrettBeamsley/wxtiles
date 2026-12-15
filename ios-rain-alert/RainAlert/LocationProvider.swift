import CoreLocation
import Foundation

@MainActor
final class LocationProvider: NSObject, @preconcurrency CLLocationManagerDelegate {
    let manager = CLLocationManager()
    private var continuation: CheckedContinuation<CLLocation, Error>?
    private var timeout: Task<Void, Never>?
    var onAuthorizationChange: (() -> Void)?

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyKilometer
    }

    func requestPermission() {
        switch manager.authorizationStatus {
        case .notDetermined: manager.requestWhenInUseAuthorization()
        case .authorizedWhenInUse: manager.requestAlwaysAuthorization()
        default: break
        }
    }

    static func usable(_ location: CLLocation) -> Bool {
        let age = Date().timeIntervalSince(location.timestamp)
        return location.horizontalAccuracy >= 0 && location.horizontalAccuracy <= 10_000
            && age >= 0 && age <= 300
    }

    func get() async throws -> CLLocation {
        guard manager.authorizationStatus == .authorizedAlways else {
            throw AlertError(message: "Allow location Always in Settings")
        }
        guard continuation == nil else {
            throw AlertError(message: "A location request is already in progress")
        }
        if let location = manager.location, Self.usable(location) { return location }
        return try await withTaskCancellationHandler(operation: {
            try await withCheckedThrowingContinuation { continuation in
                self.continuation = continuation
                if Task.isCancelled {
                    finish(.failure(CancellationError()))
                    return
                }
                manager.requestLocation()
                timeout = Task {
                    try? await Task.sleep(nanoseconds: 20_000_000_000)
                    if !Task.isCancelled {
                        finish(.failure(AlertError(message: "Could not obtain a recent location")))
                    }
                }
            }
        }, onCancel: {
            Task { @MainActor in self.finish(.failure(CancellationError())) }
        })
    }

    private func finish(_ result: Result<CLLocation, Error>) {
        guard let continuation = continuation else { return }
        self.continuation = nil
        timeout?.cancel()
        timeout = nil
        manager.stopUpdatingLocation()
        continuation.resume(with: result)
    }

    func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        onAuthorizationChange?()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        if let location = locations.last, Self.usable(location) {
            finish(.success(location))
        } else {
            finish(.failure(AlertError(message: "Could not obtain a recent, accurate location")))
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        finish(.failure(error))
    }
}
