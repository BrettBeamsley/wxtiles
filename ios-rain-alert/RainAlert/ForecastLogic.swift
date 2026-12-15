import Foundation

struct AlertError: LocalizedError {
    let message: String
    var errorDescription: String? { message }
}

enum ForecastLogic {
    struct Coverage {
        var rain = false
        var unknown = false

        mutating func add(_ value: UInt8) throws {
            switch value {
            case 255: rain = true
            case 0: unknown = true
            case 128: break
            default: throw AlertError(message: "Unknown alert image encoding")
            }
        }
    }

    static func pixel(latitude: Double, longitude: Double, bounds: [[Double]],
                      width: Int, height: Int) throws -> (Int, Int) {
        guard bounds.count == 2, bounds.allSatisfy({ $0.count == 2 }),
              width > 0, height > 0, width <= 4096, height <= 4096 else {
            throw AlertError(message: "Invalid forecast bounds or grid")
        }
        let south = bounds[0][0], west = bounds[0][1]
        let north = bounds[1][0], east = bounds[1][1]
        guard [latitude, longitude, south, west, north, east].allSatisfy(\.isFinite),
              (-85...85).contains(latitude), (-180...180).contains(longitude),
              south < north, west < east, west >= -180, east <= 360,
              south > -85, north < 85 else {
            throw AlertError(message: "Invalid forecast bounds or location")
        }
        var lon = longitude
        while lon < west { lon += 360 }
        guard lon < east, latitude > south, latitude <= north else {
            throw AlertError(message: "Your location is outside forecast coverage")
        }
        func mercator(_ lat: Double) -> Double {
            log(tan(.pi / 4 + lat * .pi / 360))
        }
        let x = Int(floor((lon - west) / (east - west) * Double(width)))
        let y = Int(floor((mercator(north) - mercator(latitude)) /
                          (mercator(north) - mercator(south)) * Double(height)))
        guard (0..<width).contains(x), (0..<height).contains(y) else {
            throw AlertError(message: "Your location is outside forecast coverage")
        }
        return (x, y)
    }

    static func window(_ times: [Date], now: Date) throws -> [Int] {
        var first: Int?
        for i in times.indices {
            if i > 0 {
                let gap = times[i].timeIntervalSince(times[i - 1])
                guard gap > 0, gap <= 600 else {
                    throw AlertError(message: "Forecast frames are missing or out of order")
                }
            }
            if times[i] <= now { first = i }
        }
        guard let first = first else {
            throw AlertError(message: "Forecast does not cover the current time")
        }
        let end = now.addingTimeInterval(40 * 60)
        var result: [Int] = []
        for i in first..<times.count {
            result.append(i)
            if times[i] >= end { return result }
        }
        throw AlertError(message: "Forecast does not cover the next 40 minutes")
    }

    static func validateFreshness(_ analysis: Date, now: Date) throws {
        let age = now.timeIntervalSince(analysis)
        guard age >= -120, age <= 20 * 60 else {
            throw AlertError(message: "Radar forecast is stale or has a future timestamp")
        }
    }
}
