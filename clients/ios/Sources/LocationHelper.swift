import Foundation
import CoreLocation

struct GpsFixPayload: Encodable {
    let latitude: Double
    let longitude: Double
    let accuracy_meters: Double
    let timestamp_ms: Int64
}

/// Acquires a strictly FRESH CoreLocation fix (never returns stale cached coordinates).
final class LocationHelper: NSObject, CLLocationManagerDelegate {
    private let manager = CLLocationManager()
    private var completion: ((Result<GpsFixPayload, Error>) -> Void)?
    private var startDate: Date?
    private var bestLocation: CLLocation?
    private var timeoutWork: DispatchWorkItem?

    override init() {
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBestForNavigation
        manager.distanceFilter = kCLDistanceFilterNone
    }

    func requestPermissionIfNeeded() {
        if manager.authorizationStatus == .notDetermined {
            manager.requestWhenInUseAuthorization()
        }
    }

    func requestFreshFix(timeoutSeconds: TimeInterval = 12, completion: @escaping (Result<GpsFixPayload, Error>) -> Void) {
        self.completion = completion
        self.bestLocation = nil
        self.startDate = Date()

        let status = manager.authorizationStatus
        if status == .denied || status == .restricted {
            finish(.failure(NSError(domain: "GeoTagAR", code: 403, userInfo: [NSLocalizedDescriptionKey: "Location permission denied."])))
            return
        }
        if status == .notDetermined {
            manager.requestWhenInUseAuthorization()
        }

        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            if let loc = self.bestLocation, loc.horizontalAccuracy >= 0 {
                self.finish(.success(self.toPayload(loc)))
            } else {
                self.finish(.failure(NSError(domain: "GeoTagAR", code: 504, userInfo: [NSLocalizedDescriptionKey: "Timed out waiting for fresh GPS fix."])))
            }
        }
        self.timeoutWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + timeoutSeconds, execute: work)
        manager.startUpdatingLocation()
    }

    func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let startDate else { return }
        for loc in locations {
            guard loc.horizontalAccuracy >= 0 else { continue }
            // Reject stale fixes older than request start minus 5s
            if loc.timestamp < startDate.addingTimeInterval(-5) { continue }
            if bestLocation == nil || loc.horizontalAccuracy < bestLocation!.horizontalAccuracy {
                bestLocation = loc
            }
            if loc.horizontalAccuracy <= 25 {
                finish(.success(toPayload(loc)))
                return
            }
        }
    }

    func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {
        if let loc = bestLocation, loc.horizontalAccuracy >= 0 {
            finish(.success(toPayload(loc)))
        } else {
            finish(.failure(error))
        }
    }

    private func toPayload(_ loc: CLLocation) -> GpsFixPayload {
        GpsFixPayload(
            latitude: loc.coordinate.latitude,
            longitude: loc.coordinate.longitude,
            accuracy_meters: loc.horizontalAccuracy,
            timestamp_ms: Int64(loc.timestamp.timeIntervalSince1970 * 1000)
        )
    }

    private func finish(_ result: Result<GpsFixPayload, Error>) {
        timeoutWork?.cancel()
        timeoutWork = nil
        manager.stopUpdatingLocation()
        let cb = completion
        completion = nil
        DispatchQueue.main.async {
            cb?(result)
        }
    }
}
