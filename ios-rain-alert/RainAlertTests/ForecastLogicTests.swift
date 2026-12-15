import XCTest
import CoreGraphics
import ImageIO
@testable import RainAlert

final class ForecastLogicTests: XCTestCase {
    func testCoverageDistinguishesRainDryAndUnknown() throws {
        var coverage = ForecastLogic.Coverage()
        try coverage.add(128)
        XCTAssertFalse(coverage.rain)
        XCTAssertFalse(coverage.unknown)
        try coverage.add(0)
        try coverage.add(255)
        XCTAssertTrue(coverage.rain)
        XCTAssertTrue(coverage.unknown)
        XCTAssertThrowsError(try coverage.add(42))
    }

    func testForecastWindowAndFreshness() throws {
        let base = Date(timeIntervalSince1970: 0)
        let times = (0...6).map { base.addingTimeInterval(Double($0 * 600)) }
        XCTAssertEqual(try ForecastLogic.window(times, now: base.addingTimeInterval(900)), [1, 2, 3, 4, 5, 6])
        XCTAssertThrowsError(try ForecastLogic.window([times[0], times[2]], now: base))
        XCTAssertThrowsError(try ForecastLogic.window(Array(times.prefix(2)), now: base))
        XCTAssertNoThrow(try ForecastLogic.validateFreshness(base, now: base.addingTimeInterval(1200)))
        XCTAssertThrowsError(try ForecastLogic.validateFreshness(base, now: base.addingTimeInterval(1201)))
        XCTAssertThrowsError(try ForecastLogic.validateFreshness(base, now: base.addingTimeInterval(-121)))
    }

    func testMercatorPixelAndCoverageBoundary() throws {
        let point = try ForecastLogic.pixel(latitude: -40, longitude: -175,
            bounds: [[-48, 170], [-33, 190]], width: 300, height: 300)
        XCTAssertEqual(point.0, 225)
        XCTAssertTrue((131...149).contains(point.1))
        XCTAssertThrowsError(try ForecastLogic.pixel(latitude: -50, longitude: 175,
            bounds: [[-48, 165], [-33, 180]], width: 300, height: 300))
    }

    func testAlertImageSamplesNorthUpWithoutChangingGrayValues() throws {
        let bytes: [UInt8] = [255, 128, 0, 255]
        let provider = try XCTUnwrap(CGDataProvider(data: Data(bytes) as CFData))
        let image = try XCTUnwrap(CGImage(width: 2, height: 2, bitsPerComponent: 8,
            bitsPerPixel: 8, bytesPerRow: 2, space: CGColorSpaceCreateDeviceGray(),
            bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
            provider: provider, decode: nil, shouldInterpolate: false, intent: .defaultIntent))
        let png = NSMutableData()
        let destination = try XCTUnwrap(CGImageDestinationCreateWithData(png, "public.png" as CFString, 1, nil))
        CGImageDestinationAddImage(destination, image, nil)
        XCTAssertTrue(CGImageDestinationFinalize(destination))
        let client = ForecastClient()
        XCTAssertEqual(try client.value(png as Data, width: 2, height: 2, x: 0, y: 0), 255)
        XCTAssertEqual(try client.value(png as Data, width: 2, height: 2, x: 1, y: 0), 128)
        XCTAssertEqual(try client.value(png as Data, width: 2, height: 2, x: 0, y: 1), 0)
        XCTAssertThrowsError(try client.value(png as Data, width: 3, height: 2, x: 0, y: 0))
    }
}
