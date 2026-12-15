import Foundation
import CoreLocation
import CoreGraphics
import ImageIO

private struct Manifest: Decodable {
    struct Grid: Decodable {
        let crs: String
        let northUp: Bool
        let shape: [Int]
    }
    struct Product: Decodable {
        struct Frame: Decodable {
            let validTime: String
            let leadMinutes: Int
            let radarWeight: Double
            let alertImage: String?
        }
        let id: String
        let frames: [Frame]
    }
    let schemaVersion: Int
    let product: String
    let analysisTime: String
    let bounds: [[Double]]
    let grid: Grid
    let products: [Product]
}

struct ForecastResult {
    let rain: Bool
    let unknown: Bool
    let analysis: Date
}

private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct ForecastClient {
    private let base = URL(string: "https://brettbeamsley.github.io/wxtiles/main/nowcast/")!

    private func download(_ url: URL, limit: Int) async throws -> Data {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 15
        config.timeoutIntervalForResource = 30
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(from: url)
        guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
            throw AlertError(message: "Forecast server returned an unsuccessful response")
        }
        var data = Data()
        for try await byte in bytes {
            guard data.count < limit else {
                throw AlertError(message: "Forecast response is too large")
            }
            data.append(byte)
        }
        return data
    }

    private func parseDate(_ text: String) throws -> Date {
        let formatter = ISO8601DateFormatter()
        if let date = formatter.date(from: text) { return date }
        formatter.formatOptions.insert(.withFractionalSeconds)
        guard let date = formatter.date(from: text) else {
            throw AlertError(message: "Invalid forecast timestamp")
        }
        return date
    }

    func value(_ data: Data, width: Int, height: Int, x: Int, y: Int) throws -> UInt8 {
        guard let source = CGImageSourceCreateWithData(data as CFData, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil),
              image.width == width, image.height == height else {
            throw AlertError(message: "Alert image dimensions do not match the forecast")
        }
        var pixels = [UInt8](repeating: 0, count: width * height * 2)
        let drawn = pixels.withUnsafeMutableBytes { bytes -> Bool in
            guard let context = CGContext(data: bytes.baseAddress, width: width, height: height,
                bitsPerComponent: 8, bytesPerRow: width * 2, space: CGColorSpaceCreateDeviceGray(),
                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.interpolationQuality = .none
            context.translateBy(x: 0, y: CGFloat(height))
            context.scaleBy(x: 1, y: -1)
            context.draw(image, in: CGRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
            return true
        }
        guard drawn, pixels[(y * width + x) * 2 + 1] == 255 else {
            throw AlertError(message: "Could not decode alert data")
        }
        return pixels[(y * width + x) * 2]
    }

    func check(location: CLLocation, now: Date) async throws -> ForecastResult {
        var components = URLComponents(url: base.appendingPathComponent("manifest.json"),
                                       resolvingAgainstBaseURL: false)!
        components.queryItems = [URLQueryItem(name: "t", value: String(Int(now.timeIntervalSince1970)))]
        let manifest = try JSONDecoder().decode(Manifest.self,
            from: await download(components.url!, limit: 2_000_000))
        guard manifest.schemaVersion == 3, manifest.product == "radar-wrf-pysteps-blend",
              manifest.grid.crs == "EPSG:3857", manifest.grid.northUp,
              manifest.grid.shape.count == 2 else {
            throw AlertError(message: "Unsupported forecast format")
        }
        let analysis = try parseDate(manifest.analysisTime)
        try ForecastLogic.validateFreshness(analysis, now: now)
        let height = manifest.grid.shape[0], width = manifest.grid.shape[1]
        let (x, y) = try ForecastLogic.pixel(latitude: location.coordinate.latitude,
            longitude: location.coordinate.longitude, bounds: manifest.bounds, width: width, height: height)
        guard let product = manifest.products.first(where: { $0.id == "radar_mean" }) else {
            throw AlertError(message: "Radar forecast product is unavailable")
        }
        let times = try product.frames.map { try parseDate($0.validTime) }
        let selected = try ForecastLogic.window(times, now: now)
        var coverage = ForecastLogic.Coverage()
        for index in selected {
            try Task.checkCancellation()
            let frame = product.frames[index]
            guard (0...60).contains(frame.leadMinutes), frame.radarWeight == 1,
                  analysis.addingTimeInterval(Double(frame.leadMinutes * 60)) == times[index] else {
                throw AlertError(message: "Alert frame is not a valid radar forecast")
            }
            guard let path = frame.alertImage,
                  path.range(of: #"^runs/[A-Za-z0-9_-]+/alert_[0-9]{3}\.png$"#,
                             options: .regularExpression) != nil else {
                throw AlertError(message: "Alert data is unavailable or has an invalid path")
            }
            let data = try await download(base.appendingPathComponent(path), limit: 4_000_000)
            try coverage.add(value(data, width: width, height: height, x: x, y: y))
        }
        let finished = Date()
        try ForecastLogic.validateFreshness(analysis, now: finished)
        guard Set(selected).isSuperset(of: try ForecastLogic.window(times, now: finished)) else {
            throw AlertError(message: "Forecast window changed during the check; retry")
        }
        return ForecastResult(rain: coverage.rain, unknown: coverage.unknown, analysis: analysis)
    }
}
